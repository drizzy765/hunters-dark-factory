# Exposure — Stage 3

Build and start the service:

```sh
docker build -t exposure-stage-3 .
docker run -d --name exposure-stage-3 -e PORT=8080 -p 8080:8080 exposure-stage-3
```

Check health:

```sh
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/health
```

The service listens on `0.0.0.0:$PORT` and answers `GET /health` with `200` once ready.
It uses only the Python 3 standard library and SQLite, with its database at
`/app/data/exposure.sqlite3` inside the container. State survives a stop and start of the same
container (`docker stop exposure-stage-3 && docker start exposure-stage-3`).

Operations dashboard: `GET /dashboard` serves a self-contained page (no external hosts); enter the ops token to load the summary and exposures. Stage-3 endpoints include release `requires`, exposure `via`, dependency-aware plans, `as_of` history on exposures/summary/deployments, stage-1/2 export import, and `POST /yanks`, `POST /freezes` and ecosystem-scoped packages/versions/exposures.
