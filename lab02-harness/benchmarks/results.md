# Baseline vs harness

Same input, same model/network. Numbers come from the last real run
(model `deepseek/deepseek-v4.1-flash`, working window `HARNESS_WORKING_CONTEXT_LIMIT=25000`).
No improvement is assumed: the harness may spend more tokens (guardrails,
compaction) but keeps peak context lower and retains the facts.

| Metric | baseline | harness |
|---|---|---|
| Success | True | True |
| Peak context (tokens) | 25624 | 9422 |
| Input tokens | 117745 | 236490 |
| Output tokens | 7190 | 19791 |
| Tool calls | 28 | 11 |
| Model calls | 8 | 4 |
| Compactions | 0 | 3 |
| Time (s) | 38.081 | 109.499 |
| Retained facts | 5 | 4 |

Notes: compactions: 3
