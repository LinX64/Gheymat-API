# Publishing once from another machine

Use this only when the normal publishing runs are down. It builds the feed once and can deploy it.

```
python tools/backup_publish.py            # dry run: build and check, deploy nothing
python tools/backup_publish.py --deploy   # build, check and deploy
```

## Before

1. Python 3.12 with `pip install --require-hashes -r requirements.txt`, Node 22, `git`, and `gh` signed in.
2. Pause the scheduler first. It keeps asking for a new run about every 10 minutes, and each waiting run stops the backup. Then cancel the waiting run. If GitHub cannot cancel it, it stops blocking the backup after 10 minutes, but it can still start: check the list of runs again right before `--deploy`. A run in progress always stops the backup.
3. Set these in the environment, with the same names as the repository secrets. Never put them on a command line or in a file in this folder.
   - Always: `GHEYMAT_PAYLOAD_KEY`, `GHEYMAT_SIGNING_KEY`
   - Optional: `GHEYMAT_STATE_KEY`
   - With `--deploy`: `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`
4. Set `GHEYMAT_ORDER` to the value of the repository variable of the same name.

## What it does

1. Stops if a publish run is active.
2. Downloads the published copy, then replaces every document that is newer on the live site.
3. Stops if that state is incomplete or older than the live feed.
4. Builds and checks the feed in a temporary folder, which is always deleted.
5. With `--deploy`, checks for an active run and a newer live feed again, then deploys.

A refused run prints the reason and exits with code 3. It sends no messages, and it does not refresh history, forecasts or news. Until the normal runs are back, coin market sizes and the Syrian pound are left out.

## Options

- `--state FOLDER`: start from a saved copy of the published files when they cannot be downloaded. The folder is not changed.
- `--allow-unknown-runs`: continue when the list of runs cannot be read. An active run still stops it.
