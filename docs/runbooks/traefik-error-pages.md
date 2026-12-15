# Runbook: páginas de error personalizadas (Traefik + error-pages)

Las páginas de error bonitas las sirve `error-pages` (chart `tarampampam/error-pages`, Service `error-pages:8080`,
rutas `/<código>.html`). Traefik las usa mediante un middleware de tipo `errors`.
Los cambios van por GitOps (PR a `main`, Flux aplica). Los comandos de este documento son de solo lectura.

## Cómo está conectado

| Pieza | Fichero |
|---|---|
| Aplicación | `cluster/apps/networking/error-pages/helm-release.yaml` |
| Middleware `errors` (`query: /{status}.html`) | `cluster/apps/networking/traefik/middlewares/error-pages.yaml` |
| Enlace al entrypoint | `cluster/apps/networking/traefik/helm-release.yaml`, `ports.websecure.http.middlewares` |

El enlace se traduce en el argumento `--entryPoints.websecure.http.middlewares=networking-error-pages@kubernetescrd`
y se aplica a todos los routers de `websecure`. Los Ingress **no** necesitan ninguna anotación adicional.

**Regla clave:** un `Middleware` que existe pero no está referenciado por un router o un entrypoint no hace nada.
Ese fue el fallo original: el middleware estaba desplegado y nadie lo usaba (PR #426).

## Diagnóstico paso a paso

1. El backend sirve las páginas (IP del pod con `kubectl -n networking get pod -l app.kubernetes.io/name=error-pages -o wide`):

   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' http://<ip-pod>:8080/404.html
   ```

   Esperado: `200`.

2. El middleware existe. Hay que usar el nombre completo, porque `middleware` a secas resuelve al CRD antiguo
   `traefik.containo.us` y responde NotFound:

   ```sh
   kubectl -n networking get middlewares.traefik.io error-pages -o jsonpath='{.spec.errors.status}'
   ```

3. Está enlazado al entrypoint:

   ```sh
   ARGS='{.spec.template.spec.containers[0].args}'
   kubectl -n networking get deploy traefik -o jsonpath="$ARGS" \
     | tr ',' '\n' | grep middlewares
   ```

4. Prueba de extremo a extremo (host que existe, ruta que no):

   ```sh
   curl -sk --resolve traefik.alekssro.com:443:192.168.68.21 \
     https://traefik.alekssro.com/nonexistent | grep -io '<title[^>]*>[^<]*'
   ```

   Correcto: `<title ...>Not Found`. Incorrecto: el texto plano `404 page not found` (lo genera Traefik).

5. Log de Traefik: `kubectl -n networking logs deploy/traefik --tail=200 | grep -i error`.

## Límites conocidos (no son fallos)

- **Host desconocido:** no hay certificado (`sniStrict: true` y cert-manager solo emite certificados por host), así que
  el handshake TLS falla antes de llegar a ningún middleware (`tls: no certificates configured`).
  Se eliminó un IngressRoute comodín que apuntaba al secret inexistente `error-pages-tls`; no volver a añadirlo.
- **Rutas sin router:** el 404 propio de Traefik cuando ninguna ruta coincide no se reescribe.
- **Códigos filtrados:** `403, 404, 500, 502, 503, 504`. No usar `400-599`: sustituir el cuerpo de 400/401/409 rompe
  APIs y logins de las apps. Un código fuera de la lista del chart (p. ej. 501) mostraría la página 404.
  Si una API necesita el cuerpo JSON de un 404, quitar `"404"` de la lista.

## Cambiar la configuración

- Modificar `ports.websecure.http.middlewares` reinicia Traefik (1 réplica): unos segundos sin ingress.
- Después del merge: `kubectl -n flux-system get kustomization apps` debe mostrar la revisión nueva aplicada,
  y repetir los pasos 3 y 4.
