# Training data for local fine-tunes

WayPoint logs two kinds of examples on your PC while it runs (git-ignored, never uploaded):

| Log | What goes in | Goal |
| --- | --- | --- |
| `backend/training_data/fields.jsonl` | Every field auto-fill filled (label, type, options, answer, tier) and what the field really held: read every few seconds while a filled form waits for you, saved per step (Workday Next, a new page), and once more on Mark submitted. A difference = your correction (counts 3x). | ~1000 |
| `backend/training_data/grades.jsonl` | Every Gemini grade with the job description and the model's JSON. Your own grade replaces the score (counts 3x). Old local-8B grades are skipped. | ~400 |

Check progress: `http://localhost:8000/api/training/status`, or
`python scripts/export_training_data.py` in `backend/`.

When close, run it with `--export` and open `finetune_qwen3_8b.ipynb` (Colab or a 16 GB GPU).

Turn logging off with `WAYPOINT_TRAINING_LOG=0` in `backend/.env`.
