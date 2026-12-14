"""Langfuse and local fallback governed prompt registry adapters."""

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider

from src.adapters.telemetry.otel_emitter import TelemetryManager
from src.domain.governance import PromptBuilder
from src.domain.ports.prompt_registry import PromptRegistryPort
from src.domain.prompts import (
    DEFAULT_SYSTEM_TEMPLATE,
    GovernedPromptTemplate,
    PromptSource,
    PromptStage,
    build_fallback_template,
)


def _classify_fetch_error(exc: Exception) -> str:
    """Map an exception raised by the Langfuse prompt client into a fallback reason."""
    msg = f"{type(exc).__name__}: {exc}".lower()
    if "401" in msg or "403" in msg or "unauthorized" in msg or "forbidden" in msg:
        return "auth_error"
    if "404" in msg or "notfound" in msg or "not found" in msg:
        return "not_found"
    return "unreachable"


def _extract_chat_templates(raw_prompt: Any) -> tuple[str, str] | None:
    """Extract (system_template, user_template) from a Langfuse prompt object."""
    body = getattr(raw_prompt, "prompt", None)
    if isinstance(body, str):
        return DEFAULT_SYSTEM_TEMPLATE, body
    if isinstance(body, list):
        system_parts: list[str] = []
        user_parts: list[str] = []
        for item in body:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "")).strip().lower()
            content = item.get("content")
            if not isinstance(content, str):
                continue
            if role == "system":
                system_parts.append(content)
            elif role == "user":
                user_parts.append(content)
        if user_parts:
            system_text = "\n\n".join(system_parts).strip() or DEFAULT_SYSTEM_TEMPLATE
            user_text = "\n\n".join(user_parts)
            return system_text, user_text
    return None


class LocalFallbackPromptRegistryAdapter(PromptRegistryPort):
    """Offline prompt registry always returning the built-in synthesis template."""

    def resolve_prompt(self, name: str, stage: PromptStage) -> GovernedPromptTemplate:
        """Return the built-in local fallback template tagged with stage and name."""
        return build_fallback_template(stage=stage, reason="disabled", name=name)


class LangfusePromptRegistryAdapter(PromptRegistryPort):
    """Stage-labeled prompt registry backed by Langfuse with bounded TTL cache and fallback."""

    def __init__(
        self,
        *,
        host: str,
        public_key: str,
        secret_key: str,
        fetch_timeout_seconds: float = 1.5,
        cache_ttl_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
        telemetry_manager: TelemetryManager | None = None,
    ) -> None:
        """Initialize the Langfuse prompt registry client.

        Args:
            host: Base URL of the Langfuse server.
            public_key: Langfuse project public API key.
            secret_key: Langfuse project secret API key.
            fetch_timeout_seconds: Hard upper bound in seconds for a remote fetch.
            cache_ttl_seconds: In-memory cache TTL in seconds before re-fetching.
            clock: Optional monotonic clock callable for deterministic testing.
            telemetry_manager: Optional operational telemetry manager for health metrics.
        """
        self.fetch_timeout_seconds = fetch_timeout_seconds
        self.cache_ttl_seconds = cache_ttl_seconds
        self._clock = clock or time.monotonic
        self._telemetry = telemetry_manager
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, PromptStage], tuple[float, GovernedPromptTemplate]] = {}
        self._client = Langfuse(
            host=host,
            public_key=public_key,
            secret_key=secret_key,
            tracer_provider=TracerProvider(),
            debug=False,
        )

    def _fetch_remote(self, name: str, stage: PromptStage) -> Any:
        """Fetch raw prompt object from Langfuse by stage label."""
        return self._client.get_prompt(
            name,
            label=stage.value,
            type="chat",
            cache_ttl_seconds=0,
            max_retries=0,
            fetch_timeout_seconds=max(1, int(self.fetch_timeout_seconds)),
        )

    def _record_resolution(
        self,
        *,
        resolved: GovernedPromptTemplate,
        started_at: float,
    ) -> GovernedPromptTemplate:
        """Emit non-sensitive operational metrics/warnings for a prompt resolution."""
        if self._telemetry is not None:
            latency_ms = round((time.perf_counter() - started_at) * 1000, 3)
            self._telemetry.record_prompt_resolution(
                stage=resolved.stage.value,
                source=resolved.source.value,
                latency_ms=latency_ms,
                fallback_reason=resolved.fallback_reason,
                emit_warning=resolved.source == PromptSource.FALLBACK,
            )
        return resolved

    def resolve_prompt(self, name: str, stage: PromptStage) -> GovernedPromptTemplate:
        """Resolve a stage-labeled prompt from cache, Langfuse, or deterministic fallback.

        Args:
            name: Prompt name in Langfuse.
            stage: Environment stage label (``staging`` or ``production``).

        Returns:
            Validated GovernedPromptTemplate with provenance metadata.
        """
        started_at = time.perf_counter()
        cache_key = (name, stage)
        now = self._clock()
        if self.cache_ttl_seconds > 0:
            with self._lock:
                cached = self._cache.get(cache_key)
                if cached is not None:
                    expires_at, template = cached
                    if now < expires_at:
                        return self._record_resolution(
                            resolved=template.model_copy(update={"source": PromptSource.CACHE}),
                            started_at=started_at,
                        )

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(self._fetch_remote, name, stage)
        try:
            raw_prompt = future.result(timeout=self.fetch_timeout_seconds)
        except FuturesTimeoutError:
            executor.shutdown(wait=False, cancel_futures=True)
            return self._record_resolution(
                resolved=build_fallback_template(stage=stage, reason="timeout", name=name),
                started_at=started_at,
            )
        except Exception as exc:
            executor.shutdown(wait=False, cancel_futures=True)
            return self._record_resolution(
                resolved=build_fallback_template(
                    stage=stage,
                    reason=_classify_fetch_error(exc),
                    name=name,
                ),
                started_at=started_at,
            )
        finally:
            executor.shutdown(wait=False)

        extracted = _extract_chat_templates(raw_prompt)
        if extracted is None:
            return self._record_resolution(
                resolved=build_fallback_template(stage=stage, reason="invalid_template", name=name),
                started_at=started_at,
            )

        system_template, user_template = extracted
        if not system_template.strip() or not PromptBuilder.validate_template(user_template):
            return self._record_resolution(
                resolved=build_fallback_template(stage=stage, reason="invalid_template", name=name),
                started_at=started_at,
            )

        raw_version = getattr(raw_prompt, "version", None)
        version = raw_version if isinstance(raw_version, int) and raw_version >= 1 else 1

        resolved = GovernedPromptTemplate(
            name=name,
            version=version,
            stage=stage,
            source=PromptSource.REMOTE,
            system_template=system_template,
            user_template=user_template,
        )

        if self.cache_ttl_seconds > 0:
            with self._lock:
                self._cache[cache_key] = (self._clock() + self.cache_ttl_seconds, resolved)

        return self._record_resolution(resolved=resolved, started_at=started_at)
