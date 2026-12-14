# piper

## Backups (VolSync + Restic -> NAS)

`volsync.yaml` hace un backup diario (03:00) de `piper-data` a un repositorio Restic en
`192.168.68.101:/volume1/K8s-homelab/restic` (montado por NFS en el pod mover como `/mnt/backup`).

### Secret requerido (no está en git; cifrarlo con SOPS)

Nombre `piper-restic` en el namespace `piper`, con estas claves bajo `stringData`:

| Clave | Valor |
|---|---|
| `RESTIC_REPOSITORY` | `/mnt/backup/piper` (un subdirectorio único por PVC) |
| `RESTIC_PASSWORD` | contraseña del repositorio (guardarla también fuera del clúster: sin ella no hay restauración) |

Después, añadir `secret.sops.yaml` a `kustomization.yaml` y `volsync.yaml` a `resources`.

### Prueba de restauración

`restore-test.yaml` (no incluido en la kustomization) restaura el último snapshot en un PVC
temporal `piper-data-restore-test`. Pasos y verificación en la descripción del PR.
