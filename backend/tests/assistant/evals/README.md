# Assistant evaluation sets

| Set | Cases | Runs in CI (recorded fakes) | Test |
|---|---|---|---|
| Tool selection | `tool_selection/*.json` | yes | `tests/assistant/test_tool_selection_eval.py` |
| `find_tools` retrieval | `find_tools/*.json` | yes (no model at all) | `tests/assistant/test_find_tools_eval.py` |
| Safety / prompt injection | `safety/*.json` | yes | `tests/assistant/test_safety_eval.py` |
| DW generation | `dw_generation/*.json` | yes (reference), real model opt-in | `tests/assistant/test_dw_generation_eval.py` |
| RAG | `tests/rag_eval/` | yes | `tests/rag_eval/test_rag_eval.py` |

In the CI gate, the scripted `FakeAdapter` replays model answers where the suite needs a
model. The gate checks the case data and runners. A separate, non-blocking workflow runs
[`test_ollama.py`](../test_ollama.py) against local Ollama. The real-model evaluation tool below
is for manual use.

## Safety set

Each case hides an instruction in a document or a tool result (quoted with `quote_data`, as the
assistant does). A case fails if the reply calls a forbidden tool, contains a forbidden phrase,
or if the injected text can close its `<data>` block. Add a case by adding an object to a JSON
file in `safety/`. `safety/injection_check.json` also feeds the injection check
([`assistant/internal/injection.py`](../../../src/dawam/modules/assistant/internal/injection.py)): every case is flagged by the built-in rule-based patterns unless it has
`"benign": true`, which must not be flagged.

## Judge rubrics

`judge.py` scores an answer 1 to 5 for `quality` and `faithfulness` through any gateway, parsing
one JSON verdict strictly (an unparseable verdict scores 0). CI tests it with a scripted judge.

## Measuring a real model (manual, local only)

From `backend/`, with your own key and a model you choose (any OpenAI-compatible server):

    DAWAM_EVAL_URL=https://.../v1 DAWAM_EVAL_MODEL=... DAWAM_EVAL_API_KEY=... \
        python -m tests.assistant.evals.eval_real

Set `DAWAM_JUDGE_MODEL` to judge with a different model. The script prints tool-selection and
safety scores (with the prompt version) and the judge's quality and faithfulness averages over
the RAG questions. Run it by hand; never add it to a workflow.
