# ScholarPulse research note

[PDF](ScholarPulse.pdf) · [English text](article.md) · [متن فارسی](article.fa.md) · [Results](results.csv) · [Replay](replay.py)

## Reproduce the table

Use Python 3.12 with the repository requirements. Run from the repository root in an isolated environment. The script reads only the archived database and emits aggregate counts. No Ollama service or live feeds are required.

```powershell
python -m pip install -r requirements.txt
git archive --format=zip -o snapshot.zip ba4895f data/scholarpulse.db
Expand-Archive snapshot.zip -DestinationPath snapshot
Get-FileHash snapshot/data/scholarpulse.db
python -m paper.replay snapshot/data/scholarpulse.db
```

The expected SHA-256 is `5B614B333C7A8AB5B0E11D97FED38CC770479EA603B5DB3F8783DDE26560F690`. Use a full clone containing the snapshot. Compare the output with results.csv. Use a static copy because the script assumes an immutable SQLite file. The paper describes an offline scoring experiment with one profile. It does not report precision, recall or live traffic.
