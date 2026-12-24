# Plane on K3s (`common-dev`)

Kustomize base for the namespace `plane`. Argo CD deploys it from `preview`, path `deploy/k8s`.
Build `kubectl kustomize deploy/k8s` to check it offline.

| Workload | Port | Service | Volume (`local-path`) |
|---|---|---|---|
| `postgres` (StatefulSet, `postgres:15.7-alpine`) | 5432 | `postgres` | 10 Gi |
| `valkey` (StatefulSet) | 6379 | `valkey` | 1 Gi |
| `rabbitmq` (StatefulSet) | 5672 | `rabbitmq` | 1 Gi |
| `plane-minio` (StatefulSet, stopped with `replicas: 0`; its volume is kept for the way back; its root login is still the AWS keys of `plane-env`) | 9000 | `plane-minio` | 20 Gi |
| `api`, `worker`, `beat` (image `plane-api`) | 8000 (api) | `api` | none |
| `mcp` (image `plane-api`, Plane MCP server, public path `/mcp`) | 8001 | `mcp` | none |
| `web`, `admin`, `space`, `live` | 3000 | same names | none |
| `proxy` (Caddy, plain HTTP) | 80, host port on `100.88.18.71` | none | none |
| `postgres-backup` (CronJob 03:00 Asia/Ho_Chi_Minh) | none | none | `plane-backups` 5 Gi, newest 7 dumps |

Sync waves: data services (0), the `migrator` Job (hook, 1), apps and proxy (2). Data volumes carry
`Prune=false`, so removing a claim from Git never deletes data.

## Ports

- `proxy.yaml`: `hostPort` (set it where the comment `PLANE_HOST_PORT` is). Plain HTTP on the tailnet IP.
- `configmap.yaml`: `PUBLIC_URL` in `plane-deploy` (replace `PLANE_PUBLIC_PORT`). Every public URL of Plane is
  copied from it. It is the HTTPS port of `tailscale serve`.

`tailscale serve --https=<public port> http://100.88.18.71:<host port>` connects the two.

## Deploy path

A push to `preview` that changes app sources runs `.github/workflows/deploy-k8s.yml`. It builds the six images
(`ghcr.io/kevinle128/plane-<app>:<short-sha>`, package visibility public) and commits the new `newTag` in
`kustomization.yaml` with `[skip ci]`. Argo CD syncs the change. The tag `0000000` in Git is the state before
the first build.

## Secret `plane-env`

Create it by hand (OMB Vault and generated values). Never commit a value. The API, worker, beat and migrator
read all keys with `envFrom`; the data services and `live` read single keys.

| Key | Note |
|---|---|
| `SECRET_KEY` | Django secret, unique |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | read by Postgres, the API and the backup job |
| `DATABASE_URL` | `postgresql://<user>:<password>@postgres:5432/<db>` |
| `RABBITMQ_USER`, `RABBITMQ_PASSWORD`, `RABBITMQ_VHOST` | read by RabbitMQ and the API |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | also the MinIO root login |
| `LIVE_SERVER_SECRET_KEY` | same value for the API and `live` |
| `VTC_SSO_PRIVATE_KEY` | VTC SSO service key from the OMB Vault |

Non-secret settings are in `plane-config` (`configmap.yaml`), including `VTC_SSO_BASE_URL` and `VTC_SSO_SERVICE_ID`.

## Secret `plane-storage`

The file storage is a Wasabi bucket that other services share; Plane keeps its objects below `AWS_S3_KEY_PREFIX`.
The API, worker, beat and migrator read this Secret with `envFrom` after `plane-env`, so its values win over the
MinIO keys there. Create it by hand from the OMB Vault. Never commit a value.

| Key | OMB Vault ref |
|---|---|
| `AWS_ACCESS_KEY_ID` | `WASABI_ACCESS_KEY` |
| `AWS_SECRET_ACCESS_KEY` | `WASABI_SERCET_ACCESS` (spelled so) |
| `AWS_S3_BUCKET_NAME` | `WASABI_BUCKET` |
| `AWS_S3_ENDPOINT_URL` | `https://` followed by `WASABI_ENDPOINT` (the Vault value has no scheme) |
| `AWS_REGION` | `WASABI_REGION` |

Never run `update_bucket`: it writes at the bucket root and sets a public-read policy on the whole bucket. It
refuses to run when `USE_MINIO` is not `1`.

## First time

1. Create the namespace and the Secrets `plane-env` and `plane-storage`.
2. Set the two ports (see "Ports") and commit.
3. Run the workflow once (`workflow_dispatch`), then make the GHCR packages public.
4. `kubectl apply -f deploy/k8s/argocd-application.yaml` on the management cluster.
5. Add the `tailscale serve` route on the node.

## Rollback

Set `newTag` in `kustomization.yaml` back to an earlier short commit and push to `preview` (Argo CD syncs it;
the commit does not start a build). Restore data from `/backups/plane-*.dump` on `plane-backups` with `pg_restore`.
Migrations are not reverted by a tag change.

Never go back to a tag older than 7754b18 while USE_MINIO is 0: such an image ignores AWS_S3_KEY_PREFIX and writes
at the root of the shared bucket.

### Back to MinIO

1. Set `replicas: 1` in `minio.yaml`, push, and wait until `plane-minio` is Ready.
2. Revert the switch commit `c6234240a`: `USE_MINIO` is `1` again, the MinIO endpoint and bucket are back in
   `plane-config`, and `envFrom` of `plane-storage` is removed. The revert conflicts in this README; keep this file
   as it is. After the sync, restart `mcp`.
3. Copy the files written to Wasabi since the switch back to MinIO, with
   `python manage.py copy_storage_objects --rows all --allow-empty-dest-prefix` in reverse: the source is the values
   of `plane-storage` with `AWS_S3_KEY_PREFIX=plane/` and `USE_MINIO=0`; `DEST_*` is MinIO with an empty
   `DEST_AWS_S3_KEY_PREFIX`. Run it twice, the second time 65 minutes after the first: upload links signed before
   the revert stay valid for one hour.
4. Run the same command with `--verify-serving` added.
