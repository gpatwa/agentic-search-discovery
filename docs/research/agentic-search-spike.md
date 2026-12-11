# Spike: OpenSearch agentic search on 3.10.1 (2026-12-11)

**Question.** What does OpenSearch's built-in agentic search provide on the version used locally (3.10.1), and could this product build its agentic roadmap on it without breaking the rule that models run offline only?

**Method.** A throwaway local container (`opensearchproject/opensearch:3.10.1`, security plugin off), probed with the plugin, settings and ML APIs, plus the official docs. No model was downloaded and no external AI service was called. The container was removed afterwards.

**Verdict.** Agentic search is built in and works. As shipped, though, it calls an LLM on every search, which conflicts with this product's offline-only rule. Two compliant routes exist; see "Fit" below.

## What 3.10.1 has
- **Bundled plugins:** `opensearch-ml` (ml-commons), `-neural-search`, `-flow-framework`, `-skills`, `-search-relevance`, `-ltr` and `-ubi`. MCP lives inside ml-commons; there is no separate plugin.
- **Default settings:**
  - On: `agent_framework_enabled`, `agentic_memory_enabled`, `unified_agent_api_enabled`, `rag_pipeline_feature_enabled`.
  - Off: `mcp_server_enabled`, `mcp_connector_enabled`, `agentic_search_template_enabled`, `connector.private_ip_enabled`.
  - `only_run_on_ml_node=true`.
  - `trusted_connector_endpoints_regex` allows only hosted providers: SageMaker, OpenAI, Cohere, DeepSeek, Google and Bedrock.
- **Tools** (`GET _plugins/_ml/tools`): `QueryPlanningTool`, `SearchTemplateFillTool`, `SearchIndexTool`, `McpStreamableHttpTool` and `WebSearchTool`.

## How it works (docs)
- **History:** agentic search arrived in 3.2 and went GA in 3.3. Amazon OpenSearch Service supports it from 3.3, with a Bedrock setup template.
- **The pieces:** an agent holding `QueryPlanningTool`, the `agentic_query_translator` search-pipeline processor, and a top-level `agentic` query.
  - A `flow` agent makes one LLM call and keeps no memory.
  - A `conversational` agent loops over tools and keeps memory.
  - An agentic query cannot be combined with aggregations or sorting in the same request.
- **The LLM call:** the planner sends the model a system prompt of about 15 KB, the user question, the index mapping and a sample document. The model replies with query DSL, which OpenSearch runs.
- **MCP server:** added in 3.0. The experimental SSE APIs were removed in 3.3 in favour of Streamable HTTP.
- **Self-hosted models:** any OpenAI-compatible endpoint works once it is added to `trusted_connector_endpoints_regex` and `connector.private_ip_enabled` is on. On the managed AWS service the second setting needs a support ticket.

## How far it got without a model
1. Registering both agent types succeeds. Running them fails ("Model ID can't be null or empty", or "no such index [.plugins-ml-model]").
2. A connector to a local address is refused until the trusted-endpoint and private-IP settings are changed. After that, the connector, model registration and deploy succeed, and a search fails only when the model can't be reached.
3. A **fixed stub program in the model slot** (always returning the same DSL) gave real hits, with the generated query in `ext.dsl_query`. So the "model" can be any HTTP service that returns DSL.
4. With no model at all, a flow agent using only `SearchIndexTool` runs. Once enabled, the MCP server answers `initialize`, registers tools and runs `tools/call` with real hits.

## Fit with this product
- **Conflict:** `QueryPlanningTool` calls the model on every search, and there is no precomputed mode. The template mode still calls the model at query time (not verified further).
- **What a customer would need:** OpenSearch 3.3 or later, an LLM connector and credentials, the trusted-endpoint and private-IP settings for a self-hosted model, an ML node (or `only_run_on_ml_node=false`), an agent and a search pipeline.
- **Compliant routes, best first:**
  1. **Expose this product's merchandising rules, synonyms, rewrites and analytics as MCP tools** for customers' own agents. No model runs on our side and no approvals are needed (backlog).
  2. **Let a customer switch on their own agentic pipeline** as an optional backend, with their own model. The query-time call is then their choice, in their cluster.
  3. **Put a deterministic service of ours in the model slot**, built from offline-approved rewrites. It stretches the feature beyond its intended use.

## Not verified
- A real model's output and its DSL quality.
- The conversational agent and its step summaries.
- The template-fill mode.
- MCP connections to external servers.
- How the managed AWS service behaves.

The smallest test with a real model needs the owner's approval for either a model download or an API key.

## Sources
- OpenSearch docs, agentic search: https://docs.opensearch.org/latest/vector-search/ai-search/agentic-search/index/
- OpenSearch docs, MCP server APIs: https://docs.opensearch.org/latest/ml-commons-plugin/api/mcp-server-apis/index/
- OpenSearch blog, private ML endpoints: https://opensearch.org/blog/connect-opensearch-to-private-ml-endpoints/
- AWS docs, agentic search: https://docs.aws.amazon.com/opensearch-service/latest/developerguide/agentic-search.html
- The New Stack on 3.3: https://thenewstack.io/opensearch-3-3s-new-ai-agents-now-generally-available-for-developers/
