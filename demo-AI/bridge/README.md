# Claude Code laptop bridge (GCP VM brain link)

Connects your **Claude Code subscription** to the agent on a **GCP VM**.  
No Anthropic API keys. The VM cannot think without this bridge.

## Flow
1. IAP tunnel → `localhost:8080`  
2. Bridge heartbeats + claims work packets  
3. Runs `claude -p …` on the laptop  
4. Commits + pushes `autodev/cloudops`  
5. VM pulls and advances the mission  

## Run
```bash
gcloud compute start-iap-tunnel cloudops-agent 8080 \
  --local-host-port=localhost:8080 --zone ZONE

export BRIDGE_TOKEN=…   # same as VM
make bridge-awake       # caffeinate + bridge (macOS)
# or: make bridge-prod
```

Keep the laptop awake. Sleep = missions pause (by design).
