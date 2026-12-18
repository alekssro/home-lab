# AI services

The AI host at `192.168.68.116` runs Ollama, Wyoming Whisper, and Wyoming
Piper. Ollama is installed natively to use the host's NVIDIA driver and runs as
the dedicated `ollama` system user. Ansible manages its systemd unit so the
service is available even when the binary was installed separately. The CLI is
configured to connect to the AI host address rather than localhost. Whisper runs
in Docker with the `small-int8` model configured for Spanish. Piper runs in
Docker on CPU with the `es_ES-sharvard-medium` voice.

To manage Ollama models, add exact `model:tag` names to `ollama_models` in
`inventory/group_vars/ai/services.yml`. The playbook checks `/api/tags` and
pulls only models that are not installed yet.

Ollama and Wyoming Whisper are restricted to NVIDIA GPU index `1` (including
Ollama's Vulkan backend). The `qwen3.5:4b` model is preloaded with an indefinite
keep-alive after service startup; other models retain Ollama's normal
keep-alive behavior. Docker must have the NVIDIA Container Toolkit configured
for GPU passthrough.

Ensure `AI-BOX` is reachable over SSH and the SSH user has sudo access. Apply
the playbook from the repository root:

```sh
task ansible:ai-services
```

In-cluster clients can reach Ollama at
`ollama.ollama.svc.cluster.local:11434`, Wyoming Whisper at
`whisper.whisper.svc.cluster.local:10300`, and Wyoming Piper at
`piper.piper.svc.cluster.local:10200`. Home Assistant can connect to Whisper at
`192.168.68.116:10300` and Piper at `192.168.68.116:10200`.
