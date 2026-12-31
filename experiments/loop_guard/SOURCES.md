# Domain prompt set (`data/domain_prompts.jsonl`): sources and licences

770 prompts: 150 each for medicine, law, finance, customer support and code, plus 20 written here that
ask for repetition (`repeat_prompts.txt`). Fetched 2026-12-31 through the Hugging Face datasets-server
(rows only, ~3.5 MB), sampled with seed 20261231 by `build_prompts.py`. Reference answers are kept
for a later judge. Used to test the gateway's loop guard, **not** to claim the models answer medical,
legal or financial questions correctly.

| domain | source | licence | prompts |
|---|---|---|---|
| medicine | PubMedQA (qiaojin/PubMedQA, pqa_labeled) | MIT | 50 |
| medicine | MedMCQA (openlifescienceai/medmcqa, validation) | Apache-2.0 | 50 |
| medicine | MMLU clinical_knowledge + college_medicine (cais/mmlu) | MIT | 50 |
| law | MMLU professional_law | MIT | 60 |
| law | MMLU international_law + jurisprudence | MIT | 50 |
| law | LegalBench rule_qa (nguha/legalbench) | CC BY 4.0 | 40 |
| finance | finance-alpaca (gbharti/finance-alpaca) | MIT | 100 |
| finance | MMLU professional_accounting | MIT | 50 |
| support | Bitext customer support (27 intents, round robin) | CDLA-Sharing-1.0 | 150 |
| code | HumanEval (openai/openai_humaneval) | MIT | 100 |
| code | MBPP sanitized test (google-research-datasets/mbpp) | CC BY 4.0 | 50 |
