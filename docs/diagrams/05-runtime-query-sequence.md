# Runtime query sequence

Sequence view for one interactive query. This diagram complements container/component views by
showing execution order and security gates from ADR 0007, ADR 0008, and ADR 0009.

The caller sends bearer identity and query text. The API validates input, validates the token, resolves caller groups, and executes security-trimmed hybrid retrieval. Qdrant applies `allowed_groups` and lifecycle status filters before returning candidates. Pre-synthesis governance (`resolve_behavior()`) deterministically short-circuits `deny_access` or empty-evidence `abstain`; when evidence survives, generation synthesizes a structured response through LiteLLM to Gemini using only that evidence.

```mermaid
sequenceDiagram
  actor U as Employee
  participant API as FastAPI + QueryOrchestrator
  participant IdP as TokenValidatorPort (OIDC / JWKS)
  participant V as FastEmbedAdapter
  participant Q as Qdrant (RetrievalPort)
  participant G as GenerationPort (LiteLLM)
  participant M as Gemini provider

  U->>API: POST /query (Authorization: Bearer, query, top_k?)
  API->>API: Validate request (422 on schema/limits)
  API->>IdP: validate_token(token)
  IdP-->>API: CallerContext (user_id + groups; 401 if invalid)
  API->>V: Embed query (dense + BM25 sparse)
  V-->>API: Query vectors
  API->>Q: retrieve(query, caller_groups, top_k) [allowed_groups + current/deprecated]
  Q-->>API: Authorized RetrievedChunks (ordered current ahead of deprecated)
  API->>API: resolve_behavior() (short-circuit deny_access or empty abstain)
  opt Authorized evidence survives
    API->>G: generate(query, evidence, user_id) [&lt;evidence&gt; XML delimiters]
    G->>M: Structured completion request
    M-->>G: Structured synthesis payload
    G-->>API: answer + behavior (ground_answer|abstain|clarify) + verified citations
  end
  API-->>U: 200 OK (answer, behavior, citations, trace_id, latency_ms)

  Note over API,Q: Retrieval never probes outside caller_groups; prohibited docs in context fail eval gates.
  Note over API,M: Upstream dependency failures and timeout budget (>10s) map to 502/504.
```
