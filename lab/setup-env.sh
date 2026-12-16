#!/bin/bash
# Writes /opt/lab-lab/lab.env with the bridge token the lab services use to reach the Claude CLI bridge.
# Optional lines the owner can add by hand: OPENROUTER_API_KEY (enables the OpenRouter backend),
# GOOGLE_API_KEY (enables Gemini on ADK), DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME (quotes from
# lab's price_cache instead of yfinance).
set -euo pipefail
mkdir -p /opt/lab-lab
chmod 700 /opt/lab-lab
umask 077
if [ ! -f /opt/lab-lab/lab.env ]; then
    {
        echo "LAB_BRIDGE_URL=http://172.19.0.1:4025"
        echo "LAB_BRIDGE_TOKEN=$(grep '^BRIDGE_TOKEN=' /opt/lab-bridge/bridge.env | cut -d= -f2-)"
        echo "LAB_PROVIDER=claude-cli"
        echo "SEC_USER_AGENT=PROV-Verify research (your-email@example.org)"
    } > /opt/lab-lab/lab.env
    echo "wrote /opt/lab-lab/lab.env"
else
    echo "/opt/lab-lab/lab.env exists; left unchanged"
fi
