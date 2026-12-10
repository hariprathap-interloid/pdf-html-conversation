# Prompt for Claude on the model PC

Copy everything below the line into a Claude Code session on the model PC (192.168.1.28).

---

Set up this Windows PC as a **local AI model server** for another computer on the same home/office network. Install what is needed, configure it, test it, and write a report. Work step by step, verify each step before moving on, and stop and ask me if something fails twice.

## Context

- This PC serves a local LLM to a document app (HTML Template Studio) running on another PC on the LAN. The app talks to it over HTTP through Ollama's **OpenAI-compatible API**.
- The model is used for **short, structured JSON answers**: classifying page regions, chart types and table structure, and small edit instructions. Some requests include a page image, so we also want a vision model.
- Hardware (already measured):
  - Windows 11 Pro, AMD Ryzen 7 9700X (8 cores / 16 threads), **16 GB RAM**.
  - **No discrete GPU** (only the graphics built into the CPU), so models run on the **CPU**.
  - 65 GB free on C:. LAN IP **192.168.1.28** over Wi-Fi.
- Nothing is installed yet: no Ollama, no LM Studio, no Docker. Python is installed.

## Rules

- **Security:**
  - The server must be reachable **only from the local network**. Never open or forward ports to the internet. Don't disable Windows Firewall or Defender.
  - Ollama has no authentication, so the firewall rule must be limited to `LocalSubnet`.
- **Admin steps:** some steps need an Administrator PowerShell. If your shell isn't elevated, show me the exact commands to paste into an elevated PowerShell, then verify the result yourself afterwards.
- **System-wide changes:** before changing sleep or power settings, or anything else system-wide that isn't listed here, ask me first.
- **Downloads:** download Ollama only from the official site (https://ollama.com) or the official `winget` package (`Ollama.Ollama`).
- **RAM:** keep the setup lean. This PC has 16 GB RAM, so only one model should be loaded at a time.

## Steps

1. **Install Ollama.**
   - Prefer `winget install --id Ollama.Ollama -e`. Otherwise use the official installer.
   - Confirm with `ollama --version`.
2. **Configure Ollama with system environment variables** (`setx ... /M`, elevated):
   - `OLLAMA_HOST=0.0.0.0:11434` to listen on the LAN.
   - `OLLAMA_MAX_LOADED_MODELS=1` and `OLLAMA_NUM_PARALLEL=1` to save RAM.
   - `OLLAMA_CONTEXT_LENGTH=8192`. Our prompts are a few thousand tokens. Don't go higher unless the RAM check in step 6 shows plenty of headroom.
   - `OLLAMA_KEEP_ALIVE=30m` to avoid reloading the model between requests.
   
   Then fully quit Ollama (system tray → Quit, or stop the process) and start it again so it reads the new variables.
3. **Firewall** (elevated):
   ```powershell
   New-NetFirewallRule -DisplayName "Ollama LAN" -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress LocalSubnet -Action Allow -Profile Any
   ```
   Verify it with `Get-NetFirewallRule -DisplayName "Ollama LAN"`.
4. **Check that it listens on the LAN.**
   - `Get-NetTCPConnection -LocalPort 11434 -State Listen` should show `0.0.0.0` (or `::`), not only `127.0.0.1`.
   - `curl.exe http://192.168.1.28:11434/api/tags` should return JSON.
5. **Download the models.**
   - Text: `qwen3:8b`
   - Vision: `qwen2.5vl:7b`
   
   Model names change. If a name doesn't exist, check https://ollama.com/library and pick the current best model of similar size (about 7–8B, 4-bit quantized, ideally under 6 GB). Tell me what you picked and why. Don't download models over about 8 GB: they won't fit in RAM alongside Windows.
6. **Benchmark each model.** Record `prompt eval rate` and `eval rate` (tokens/s) from `ollama run <model> --verbose`:
   - **Short test:** `Reply only with JSON: {"ok": true}`.
   - **Long-prompt test:** a prompt of about 2,000 words, e.g. a generated list of 150 fake invoice lines with x/y positions. Ask the model to return JSON listing which lines form a table and what its columns are. Note how long it takes before the first output token appears.
   - **Vision test** (vision model only): use Python (Pillow) to make a simple PNG with a title, a 3-column table and a small bar chart. Ask the model to describe the regions as JSON. Record the total time and whether the answer was correct.
   - While a model is running, note the RAM use (Task Manager or `Get-Process ollama*`).
7. **Test the OpenAI-compatible endpoint**, the way the app will call it:
   ```powershell
   curl.exe http://192.168.1.28:11434/v1/chat/completions -H "Content-Type: application/json" -d '{\"model\":\"qwen3:8b\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply only with JSON: {\\\"ok\\\": true}\"}]}'
   ```
   Also test Ollama's native JSON mode (`"format": "json"` on `/api/chat`), which forces valid JSON.
8. **Reliability:**
   - Check that Ollama starts automatically when Windows starts (the installer normally adds it to Startup) and say how.
   - Check the power plan's sleep timeout (`powercfg /query SCHEME_CURRENT SUB_SLEEP`). If the PC goes to sleep, the server becomes unreachable. **Ask me** before changing it.
   - Remind me to reserve 192.168.1.28 for this PC in the router (DHCP reservation). You can't do that from here.

## Report

Write `C:\Users\Public\model-pc-report.md` and also print it at the end. It should cover:

- Ollama version, the environment variables set, the firewall rule, and the listening address.
- Models installed: name, size on disk, quantization.
- A benchmark table per model and test: prompt eval tokens/s, eval tokens/s, time to first token, total time, peak RAM, and whether the answer was correct.
- The endpoint URLs the app should use:
  - `MODEL_BASE_URL=http://192.168.1.28:11434/v1`
  - `MODEL_NAME=...` (text model)
  - `MODEL_VISION_NAME=...` (vision model)
- Anything that failed, anything you changed beyond these steps, and anything I still have to do by hand (router reservation, sleep settings).
- Your recommendation: on this hardware, is the vision model fast and accurate enough to use for page analysis, or should the app send only text/structure to the text model?
