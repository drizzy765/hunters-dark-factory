# Exposure — Stage 4

Build and start the service:

```sh
docker build -t exposure-stage-4 .
docker run -d --name exposure-stage-4 -e PORT=8080 -p 8080:8080 exposure-stage-4
```

Check health:

```sh
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/health
```

The service listens on `0.0.0.0:$PORT` and answers `GET /health` with `200` once ready.
It uses only the Python 3 standard library and SQLite, with its database at
`/app/data/exposure.sqlite3` inside the container. State survives a stop and start of the same
container (`docker stop exposure-stage-4 && docker start exposure-stage-4`).

Operations dashboard: `GET /dashboard` serves a self-contained page (no external hosts); enter the ops token to load the summary and exposures. Stage-4 endpoints include advisory `amendments` and `withdrawal` with `amended_day`/`withdrawn_day`, `exploited` flags carrying `since`, moment-ordered exposure history with late scans, `as_of` plus `known` reads on exposures and summary, `POST /acceptances` with `accepted_until`, and stage-1/2/3 export import including the stage-4 format.
