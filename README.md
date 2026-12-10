# api-smoke-tests

Logs in to the Yamaha dashboard and checks that every API it uses returns a 2xx status.

```bash
pip install -r requirements.txt
cp .env.example .env        # fill in TEST_USER / TEST_PASS
python check_apis.py
```

Options: `--date YYYY-MM-DD` (default yesterday), `--include-external` (Open-Meteo + models API),
`--include-post` (tracking endpoints; these write data), `--only <text>`, `--slow <ms>`, `--verbose`.

Exit code is 0 when everything passes and 1 otherwise, so it can run in CI or a scheduler.

How auth works: `POST https://elementsenergies.com/api/login` with `{username, password}` returns a token,
which is sent as `Authorization: Bearer <token>` (the API rejects it as a cookie).
