#!/usr/bin/env python3
"""Genera manifiestos de migración Longhorn -> local-path con backups VolSync/Restic.

Fases (ver PRs de piper):
  backup   -> <dir>/volsync.yaml           ReplicationSource diario (sourcePVC = PVC actual en Longhorn)
  restore  -> <dir>/migration-step1.yaml   PVC nuevo (local-path) + ReplicationDestination de un solo uso
  (fase 2, a mano: cambiar claimName/sourcePVC al PVC nuevo y, si procede, el nodeSelector)

Uso:
  hack/volsync-gen.py backup  --dir cluster/apps/x --ns x --app x --pvc x-pvc \
        --source-node nuc7pjyhn-rookie --schedule "10 3 * * *"
  hack/volsync-gen.py restore --dir cluster/apps/x --ns x --app x --pvc x-pvc \
        --target-node nuc7pjyhn-cripple --size 1Gi

Secret requerido (lo crea el usuario con SOPS, nunca este script):
  nombre <app>-restic, claves RESTIC_REPOSITORY=/mnt/backup/<app> y RESTIC_PASSWORD.
Las entradas se añaden COMENTADAS a la kustomization de la app (volsync-gate) hasta que exista el Secret.
"""
import argparse
import pathlib

NAS = ("192.168.68.101", "/volume1/K8s-homelab/restic")


def affinity(node):
    return f"""    moverAffinity:
      nodeAffinity:
        requiredDuringSchedulingIgnoredDuringExecution:
          nodeSelectorTerms:
            - matchExpressions:
                - key: kubernetes.io/hostname
                  operator: In
                  values:
                    - {node}"""


MOVER = f"""    moverSecurityContext:
      runAsUser: 0
      runAsGroup: 0
    moverVolumes:
      - mountPath: backup # => /mnt/backup
        volumeSource:
          nfs:
            server: {NAS[0]}
            path: {NAS[1]}"""


def backup(a):
    return f"""---
# Backup diario de {a.pvc} (Restic -> NAS por NFS). Requiere el Secret `{a.app}-restic`
# (RESTIC_REPOSITORY=/mnt/backup/{a.app}, RESTIC_PASSWORD).
apiVersion: volsync.backube/v1alpha1
kind: ReplicationSource
metadata:
  name: {a.app}
  namespace: {a.ns}
spec:
  sourcePVC: {a.pvc}
  trigger:
    schedule: "{a.schedule}"
  restic:
    repository: {a.app}-restic
    copyMethod: Direct # sin snapshots CSI; copia en caliente (crash-consistent)
    pruneIntervalDays: 14
    retain:
      daily: 7
      weekly: 4
      monthly: 6
    cacheCapacity: 1Gi
    cacheStorageClassName: local-path
    # El volumen RWO está en el nodo donde corre la app: el mover debe ir al mismo nodo.
{affinity(a.source_node)}
{MOVER}
"""


def restore(a):
    new = f"{a.pvc}-local"
    return f"""---
# MIGRACIÓN {a.app}: Longhorn -> local-path (paso 1: restaurar desde backup, sin parada).
# Una sola ejecución (manual trigger, Direct): el populator de VolSync exige snapshots CSI.
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {new}
  namespace: {a.ns}
spec:
  accessModes:
    - ReadWriteOnce
  storageClassName: local-path
  resources:
    requests:
      storage: {a.size}
---
apiVersion: volsync.backube/v1alpha1
kind: ReplicationDestination
metadata:
  name: {a.app}-migrate
  namespace: {a.ns}
spec:
  trigger:
    manual: migrate-1
  restic:
    repository: {a.app}-restic
    destinationPVC: {new}
    copyMethod: Direct
    cacheStorageClassName: local-path
    # local-path es WaitForFirstConsumer: el PV queda en el nodo del mover = nodo definitivo de la app.
{affinity(a.target_node)}
{MOVER}
"""


def gate(dir_, entries, tag):
    k = pathlib.Path(dir_) / "kustomization.yaml"
    t = k.read_text()
    if f"volsync-gate:{tag}" in t:
        return
    block = "".join(f"  # - {e}\n" for e in entries)
    t = t.rstrip("\n") + f"\n  # volsync-gate:{tag} -> descomentar al añadir el Secret cifrado\n" + block
    k.write_text(t)


p = argparse.ArgumentParser()
p.add_argument("kind", choices=["backup", "restore"])
p.add_argument("--dir", required=True)
p.add_argument("--ns", required=True)
p.add_argument("--app", required=True)
p.add_argument("--pvc", required=True)
p.add_argument("--source-node")
p.add_argument("--target-node")
p.add_argument("--schedule", default="0 3 * * *")
p.add_argument("--size", default="1Gi")
a = p.parse_args()
d = pathlib.Path(a.dir)
if a.kind == "backup":
    assert a.source_node, "--source-node requerido"
    (d / "volsync.yaml").write_text(backup(a))
    gate(a.dir, ["restic.sops.yaml", "volsync.yaml"], a.app + "-backup")
else:
    assert a.target_node, "--target-node requerido"
    (d / "migration-step1.yaml").write_text(restore(a))
    gate(a.dir, ["migration-step1.yaml"], a.app + "-restore")
print("ok", a.kind, a.app)
