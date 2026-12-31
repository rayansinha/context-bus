# Contributing

```bash
docker compose up -d db
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt pre-commit
pre-commit install
pytest
```

The tests delete entries belonging to the test users `alice` and `bob`, so never point
`DATABASE_URL` at a real database. Set `TEST_LOCAL_MODEL=1` to include the local model test.

## Security

- Never commit `.env` or an API key. `pre-commit` and CI both scan for secrets.
- If a key leaks, change it in `API_KEYS` and restart. That also signs out every app that used it.
- Every query in `store.py` must filter by `user_id`. The backend connects as the table owner,
  so row level security does not check it.
- Please report security problems privately, not in a public issue.
