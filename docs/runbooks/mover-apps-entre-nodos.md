# Runbook: mover apps entre nodos (local-path + VolSync)

Las apps con PVC `local-path` quedan fijadas al nodo donde se creó el PV (`nodeAffinity` del PV).
Un pod no puede cambiar de nodo por sí solo: se queda en `Pending` con `volume node affinity conflict`.
Para moverla hay que **restaurar los datos desde Restic en un PVC nuevo en el nodo destino** y apuntar la app a él.

Todos los cambios van por GitOps (PR a `main`, Flux aplica). Los comandos `kubectl` de este documento son de
lectura salvo los marcados con **(mutación)**.

## Cuándo usar cada procedimiento

| Caso | Procedimiento | Pérdida de datos |
|---|---|---|
| Nodo sano, quiero cambiar la app de sitio (rebalanceo, mantenimiento largo) | A: movimiento planificado | Ninguna (backup final con la app parada) |
| Nodo caído y no va a volver pronto | B: nodo caído | Lo escrito desde el último backup (hasta ~24 h) |
| Nodo reiniciado o con corte de luz temporal | Ninguno: esperar | Ninguna, el pod arranca solo al volver el nodo |

Las apps con PVC `nfs-csi` (`hermes-data-nfs`, `music-assistant-pvc`, `media-data-pvc`) no necesitan nada de esto:
se mueven cambiando solo el `nodeSelector`.

## Reglas que no se saltan

- **Una app (o un grupo) por vez.** Cada fase es un PR distinto y se verifica antes de abrir el siguiente.
  No se combinan fases: el restore debe ir después del backup final, y el Deployment no debe consumir el PVC
  nuevo antes de que termine el restore (`local-path` es `WaitForFirstConsumer`: arrancaría con un volumen vacío).
- **AdGuard: una instancia cada vez, y siempre en nodos distintos.** Nunca tocar `adguard-home` y
  `adguard-home-2` a la vez (DNS caído).
- **Grupos que se mueven juntos:** los 6 PVCs del pod de `gluetun` (media-server) y el stack de Home Assistant.
  Las apps de un mismo pod comparten nodo.
- **El PVC antiguo no se borra** hasta que la app lleve funcionando en el destino y haya corrido al menos un
  backup nocturno desde el PVC nuevo. Borrarlo es destructivo (reclaim `Delete` + prune de Flux) y requiere
  confirmación explícita.
- Nodo destino: no meter apps nuevas en el control plane (`nuc7pjyhn`); `nuc7pjyhn-cripple` tiene 2 CPU
  y `nuc7pjyhn-rookie` es el más justo de RAM. Una app que llega a un nodo que nunca la ha ejecutado tarda
  2-3 min en descargar la imagen.

## Preflight (solo lectura)

Sustituir `<ns>`, `<app>` y `<pvc>`.

```bash
# 1. Dónde está cada PV local y a qué nodo está fijado
NODO='.spec.nodeAffinity.required.nodeSelectorTerms[0]'
NODO="$NODO.matchExpressions[0].values[0]"
kubectl get pv -o custom-columns=\
"PVC:.spec.claimRef.name,NS:.spec.claimRef.namespace,NODO:$NODO" \
  | grep -- '-local'

# 2. Restricciones reales del pod (nodeSelector, affinity, hostNetwork)
kubectl -n <ns> get deploy <app> -o jsonpath=\
'{.spec.template.spec.nodeSelector}{"\n"}{.spec.template.spec.affinity}{"\n"}{.spec.template.spec.hostNetwork}{"\n"}'

# 3. Último backup bueno de cada PVC de la app (debe ser Successful y reciente)
kubectl get replicationsource -n <ns> -o custom-columns=\
'NAME:.metadata.name,SRC:.spec.sourcePVC,LAST:.status.lastSyncTime,RES:.status.latestMoverStatus.result'

# 4. Capacidad del nodo destino
kubectl top nodes
kubectl describe node <destino> | grep -A8 'Allocated resources'
```

No continuar si el backup no es `Successful`, si el log del mover tiene `permission denied` / `could not be read`
(snapshot incompleto), o si el nodo destino no tiene RAM libre.

```bash
kubectl -n <ns> get replicationsource <rs> -o jsonpath='{.status.latestMoverStatus.logs}'
```

## Procedimiento A: movimiento planificado (nodo origen sano)

Variables de ejemplo: app `miapp`, PVC `miapp-config-pvc-local`, origen `nodo-a`, destino `nodo-b`.
Para varias apps repetir cada fase por app (o por grupo), nunca mezclando fases entre apps.

### Fase 1: parar la app (PR)

`replicas: 0` en el Deployment/StatefulSet. Después de que Flux aplique:

```bash
kubectl -n <ns> get pods -l <selector>   # debe quedar vacío
```

### Fase 2: backup final con la app parada (mutación, lo ejecuta el usuario)

`trigger.manual` es un **string** (no booleano). Para una sync inmediata se sustituye el trigger por uno manual.
El comando no se ha probado en este cluster; si el RS no arranca, ver el fallback más abajo.

```bash
kubectl -n <ns> patch replicationsource <rs> --type merge \
  -p '{"spec":{"trigger":{"schedule":null,"manual":"final-1"}}}'

# Esperar: lastManualSync == final-1 y result Successful
kubectl -n <ns> get replicationsource <rs> -o jsonpath=\
'{.status.lastManualSync}{" "}{.status.latestMoverStatus.result}{"\n"}'
```

Flux devuelve el `schedule` original en su siguiente reconciliación (drift correction); no hace falta revertirlo
a mano. Se comprueba con `kubectl -n <ns> get replicationsource <rs> -o jsonpath='{.spec.trigger}'`.

Fallback si el parche no dispara la sync: añadir el trigger manual en un PR (quitando temporalmente `schedule`).
Repetir para cada PVC de la app (un RS por PVC).

### Fase 3: restore en el nodo destino (PR)

Por cada PVC: un PVC nuevo (el `storageClassName` y el nodo no se pueden cambiar en uno existente; usar
sufijo nuevo, por ejemplo `-n2`) y un `ReplicationDestination` de un solo uso. Patrón validado en las migraciones:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: miapp-config-pvc-local-n2
  namespace: <ns>
spec:
  accessModes:
    - ReadWriteOnce
  storageClassName: local-path
  resources:
    requests:
      storage: 1Gi   # igual que el PVC origen
---
apiVersion: volsync.backube/v1alpha1
kind: ReplicationDestination
metadata:
  name: miapp-move-1
  namespace: <ns>
spec:
  trigger:
    manual: move-1
  restic:
    repository: miapp-restic   # el mismo Secret que usa el ReplicationSource
    destinationPVC: miapp-config-pvc-local-n2
    copyMethod: Direct
    cacheStorageClassName: local-path
    # El PV se crea en el nodo del mover: este es el nodo definitivo de la app.
    moverAffinity:
      nodeAffinity:
        requiredDuringSchedulingIgnoredDuringExecution:
          nodeSelectorTerms:
            - matchExpressions:
                - key: kubernetes.io/hostname
                  operator: In
                  values:
                    - nodo-b
    moverSecurityContext:
      runAsUser: 0
      runAsGroup: 0
    moverVolumes:
      - mountPath: backup
        volumeSource:
          nfs:
            server: 192.168.68.101
            path: /volume1/K8s-homelab/restic
```

Verificación (no pasar a la fase 4 sin esto):

```bash
kubectl -n <ns> get replicationdestination miapp-move-1 -o jsonpath=\
'{.status.lastManualSync}{" "}{.status.latestMoverStatus.result}{"\n"}'
kubectl -n <ns> get pvc miapp-config-pvc-local-n2 -o jsonpath=\
'{.status.phase}{" "}{.metadata.annotations.volume\.kubernetes\.io/selected-node}{"\n"}'
```

Esperado: `move-1 Successful` y `Bound nodo-b`. Si el namespace tiene permisos restrictivos y no lleva la anotación
`volsync.backube/privileged-movers: "true"`, el restore puede quedar incompleto: revisar
`latestMoverStatus.logs`.

### Fase 4: cambiar la app al PVC nuevo (PR)

En el mismo PR, por cada app:

1. Deployment: `claimName` al PVC nuevo, `nodeSelector` con `kubernetes.io/hostname: nodo-b`,
   `strategy: Recreate` (obligatorio si usa `hostNetwork` o RWO) y `replicas: 1`.
2. ReplicationSource: `sourcePVC` al PVC nuevo y `moverAffinity` al hostname de `nodo-b`
   (si no, el mover queda `Pending`: no puede montar el volumen). El repositorio Restic es el mismo,
   se conserva el historial.
3. Borrar el `ReplicationDestination` del repositorio (ya cumplió su función).
4. Dejar el PVC antiguo en Git como rollback.

Si hay un `nodeSelector` o una afinidad previos, comprobar que el destino los cumple
(ver AdGuard más abajo).

### Fase 5: verificación posterior

```bash
kubectl -n <ns> get pods -o wide                       # Running en nodo-b
kubectl -n <ns> logs deploy/<app> | grep -i 'permission\|error'
kubectl get pvc -n <ns>                                # el nuevo Bound
```

Arreglar la caché de VolSync, que queda fijada al nodo antiguo. Síntoma: el mover de la siguiente
sync queda `Pending` con `didn't match PersistentVolume's node affinity`. Comprobarlo:

```bash
# NODO definido como en el preflight 1
kubectl get pv -o custom-columns=\
"PVC:.spec.claimRef.name,NODO:$NODO" | grep 'volsync-src-<rs>-cache'
```

Si el nodo de la caché es el antiguo, **(mutación)** borrar el Job y luego el PVC de caché para que VolSync los recree:

```bash
kubectl -n <ns> delete job volsync-src-<rs>
kubectl -n <ns> delete pvc volsync-src-<rs>-cache
```

Después comprobar que la siguiente sync (o una manual) acaba `Successful`
y pedir al usuario que pruebe la app desde su cliente real.

Limpieza (solo tras un backup nocturno bueno desde el PVC nuevo y con confirmación explícita): PR que elimina el
PVC antiguo. Flux hace prune y el `local-path` con reclaim `Delete` borra los datos del nodo origen.

## Procedimiento B: nodo caído

Mismo flujo, sin las fases 1 y 2: el origen no responde y se restaura el último snapshot.

1. **Confirmar que el nodo no vuelve pronto.** Si es un reinicio o un corte de luz, esperar.
2. **Anotar el último backup de cada app afectada** (preflight 3): es la pérdida de datos real.
3. Los pods del nodo muerto quedan `Terminating`/`Unknown`; los nuevos, `Pending`. No hace falta hacer nada con ellos.
4. Fase 3 (restore en el nodo destino) y fase 4 (cambio de PVC, `nodeSelector` y `moverAffinity`).
   `replicas: 0` no es necesario, ya que no hay escritor vivo; Flux crea el pod nuevo en el destino.
5. Cuando el nodo viejo vuelva, su PV antiguo sigue ahí con datos obsoletos: **no re-apuntar nunca la app al PVC antiguo**.
   Retirarlo con el procedimiento de limpieza.
6. Si lo que cae es el control plane (`nuc7pjyhn`), el problema es etcd y la API, no los PVCs: está fuera del
   alcance de este runbook.

Para PostgreSQL (`life-os`) no se restaura el PVC: se restaura el último `pg_dump` del CronJob
`life-os-postgres-backup` sobre un Postgres nuevo.

## Mover varias apps

- Orden: apps pequeñas y sin estado crítico primero, críticas (Bitwarden, Home Assistant) después y de una en una.
- Una ola = un grupo de apps independientes; cada app mantiene sus propias fases y PRs, y cada fase se verifica
  por app antes de abrir la siguiente. Las apps ligeras sin dependencia entre sí pueden ir en paralelo;
  las críticas no.
- Reparto: mirar `kubectl top pods -A` por nodo y sumar requests antes de decidir; mover solo apps ligeras.
- Grupos: todos los PVCs del pod se restauran en el mismo nodo (un `moverAffinity` igual para todos).
  El pod `gluetun` lleva 6 contenedores (gluetun, qbittorrent, nzbget, prowlarr, sonarr, radarr) y 6 PVCs `-local`:
  se mueve como una unidad (`kubectl -n media-server get deploy gluetun -o jsonpath='{.spec.template.spec.volumes}'`).
  Si la afinidad del pod deja un solo nodo posible, el rebalanceo no es posible aunque se muevan los volúmenes.

## AdGuard (DNS)

Ambas instancias usan `hostNetwork` y llevan un `nodeSelector` con hostname fijo
(`adguard-home` en `nuc7pjyhn`, `adguard-home-2` en `nuc7pjyhn-cripple`). **No hay `podAntiAffinity`**:
la separación entre nodos la garantiza solo ese `nodeSelector`, así que hay que mantenerla a mano al mover una.

- Antes de elegir destino, comprobar dónde está la otra instancia y que sea otro nodo
  (`kubectl -n networking get pods -l 'service in (adguard-home,adguard-home-2)' -o wide`).
  Si las dos acaban en el mismo nodo, chocan en el puerto 53 (`hostNetwork`).
- Al mover una hay que cambiar su `nodeSelector` en el mismo PR de la fase 4.
- Mover una, verificar DNS (`dig @192.168.68.97 example.com` y `dig @192.168.68.98 example.com`), y solo
  entonces plantearse la otra.
- Los logs de AdGuard no tienen valor: se pueden restaurar vacíos si la caída es de urgencia.

## Rollback

Hasta borrar el PVC antiguo, volver atrás es otro PR que revierte la fase 4 (`claimName`, `sourcePVC`,
`moverAffinity`, `nodeSelector`). Se pierde lo escrito en el nodo destino desde el cambio. En el procedimiento B
el rollback solo es válido si el nodo origen ha vuelto y no se ha escrito en el destino.

## Checklist final

- [ ] Backup final o último backup `Successful` y revisado (sin `permission denied`)
- [ ] `ReplicationDestination` `Successful` y PVC nuevo `Bound` en el nodo destino
- [ ] Pod `Running` en el nodo destino, logs sin errores, app probada por el usuario
- [ ] `moverAffinity` y caché de VolSync en el nodo nuevo; siguiente sync `Successful`
- [ ] `ReplicationDestination` eliminado del repositorio
- [ ] PVC antiguo pendiente de limpieza (solo con confirmación explícita)
