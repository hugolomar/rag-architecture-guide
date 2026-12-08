---
description: Mandatory standards for infrastructure adapters, defensive error handling, and external dependency isolation
trigger: model_decision
---

# Infrastructure Adapter Integration Standards

All concrete infrastructure adapters residing in `src/adapters/` must strictly comply with these engineering standards to isolate external dependencies and ensure resilient operation.

## 1. Defensive Adapter Initialization & Lifecycle
Infrastructure adapters initializing third-party models, drivers, or network transports must never leak raw transport or socket exceptions:
- **Singleton Lifecycle in Services**: Heavy adapters (embedder neural weights, vector store clients, LLM gateways) must be constructed once at service startup within the application lifespan context, never instantiated on a per-request basis.
- **Scrub Low-Level Transport Errors**: Never leak raw socket timeouts or cryptic transport traces (e.g. `urllib3.ConnectTimeoutError`, raw HTTP connection drops) to upstream caller domains.
- **Actionable Operational Exceptions**: Adapters must wrap external model/driver instantiation and remote calls in explicit, domain-meaningful exception handling communicating clear prerequisites (e.g., pre-cached weights, unreachable network endpoints, down databases).

## 2. Port Contract Compliance & Defensive Filtering
Every adapter must nominally implement its corresponding domain port:
- Inherit explicitly from the corresponding abstract base class in `src/domain/ports/`.
- Adhere strictly to port signatures and return types without adding proprietary or provider-leaking parameters to the public contract.
- **Allow-List Filtering**: Access control and lifecycle filtering at external storage or retrieval boundaries must be expressed as strict allow-lists, ensuring uncataloged or missing governance states are withheld by default.

## 3. Shared Component Promotion & Concurrency Safety
When promoting an existing component (such as a CLI/batch adapter or telemetry manager) into a shared multi-request service runtime:
- **Audit Single-Thread Assumptions**: Re-verify all shared mutable state (lazy model loading, parity flags, caches) under concurrent execution (`asyncio.to_thread` / ASGI workers) and protect initialization or one-time checks with `threading.Lock`.
- **Fail Loud on Corrupt Payloads & Unknown Config**: Never mask missing payload fields, `None` text values, or uncataloged model/provider states with silent fallbacks or default coercions.
- **Tolerate Benign External Metadata Safely**: When external providers (such as an enterprise IdP) include extra non-catalog claims or roles alongside valid ones, filter or validate them deterministically into domain types rather than crashing with unhandled validation errors.
