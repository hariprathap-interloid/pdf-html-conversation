# Model PC report: local AI model server

Date: 2026-12-09. PC: Windows 11 Pro, AMD Ryzen 7 9700X (8C/16T), 16 GB RAM (15.5 GB usable), no discrete GPU, LAN IP 192.168.1.28 (Wi-Fi).

## Summary

- Ollama is installed, listens on the LAN, and only the local subnet can reach it through the firewall.
- Both models are installed and work. Each request is handled entirely on the CPU.
- Use `qwen3:8b` with **thinking turned off** (`"reasoning_effort": "none"`) for text and structure. Short JSON answers take about 1 s; a long prompt of about 5k tokens takes about 1 min.
- The vision model identifies what is on a page (title, table, chart type) but gets positions wrong. Use it only as an optional extra (see *Recommendation*).
- RAM is the tightest constraint: with a model loaded, about 15.3 of 15.5 GB is in use.

## Installation and configuration

| Item | Value |
|---|---|
| Ollama version | 0.40.21 (official winget package `Ollama.Ollama`, installed per user in `%LOCALAPPDATA%\Programs\Ollama`) |
| Listening address | `[::]:11434` (dual-stack, all interfaces) per server log; answers on `http://192.168.1.28:11434` |
| Autostart | `Ollama.lnk` in the user's Startup folder: starts when **ADMIN signs in** (not before sign-in) |

System environment variables (`setx /M`, confirmed loaded in Ollama's server log):

| Variable | Value |
|---|---|
| `OLLAMA_HOST` | `0.0.0.0:11434` |
| `OLLAMA_MAX_LOADED_MODELS` | `1` |
| `OLLAMA_NUM_PARALLEL` | `1` |
| `OLLAMA_CONTEXT_LENGTH` | `8192` |
| `OLLAMA_KEEP_ALIVE` | `30m` |

Firewall rule **"Ollama LAN"**: Inbound, Allow, TCP 11434, RemoteAddress `LocalSubnet`, Profile Any, Enabled. No ports forwarded; Windows Firewall and Defender unchanged.

## Models installed

| Model | Use | Size on disk | Size in RAM (loaded, 8k ctx) | Quantization | Parameters |
|---|---|---|---|---|---|
| `qwen3:8b` | text | 5.2 GB | 6.7 GB | Q4_K_M | 8.2B |
| `qwen2.5vl:7b` | vision | 6.0 GB | about 6–7 GB | Q4_K_M | 8.3B |

Both name****isted as written; no substitutes needed.

## Benchmarks

The tests used Ollama's API (`/api/chat`, streaming, temperature 0), which reports the same metrics as `ollama run --verbose`.

- **Peak RAM** is total system RAM in use, which is 7.0 GB with no model loaded (Windows + VS Code + Edge).
- **Long-prompt test:** 150 invoice lines (20 header lines, 1 table header, 110 table rows, 19 footer lines) with y/x positions, 5,016 tokens. The correct answer is: the table is 4 columns at x = 40/320/400/500, the rows run from y = 294 to y = 1602, and there are 110 rows.
- **Vision test:** an 800×600 PNG containing a title, a 4×3 table and a 3-bar chart.

| Model | Test | Prompt eval tok/s | Eval tok/s | Time to first token | Total | Peak RAM | Correct? |
|---|---|---|---|---|---|---|---|
| qwen3:8b | Short JSON, thinking **on** (default) | 89 | 6.3 | 0.6 s (thinking) | **48.8 s** | not measured | Yes, but thought for about 300 tokens first |
| qwen3:8b | Short JSON, thinking **off** | 118 | 7.7 | 0.2 s | **1.0 s** | not measured | Yes |
| qwen3:8b | Long, thinking off | 123 | 5.0 | **40.9 s** | 63.3 s | 15.3 GB | Partly: 4 columns, names and x correct; end y (1830) and row count (104) wrong, footer included |
| qwen3:8b | Long, JSON mode (`format: json`) | (cached) | 5.0 | 0.3 s* | 22.9 s* | 15.1 GB | Partly: start y correct, columns correct; end y and row count wrong |
| qwen3:8b | Long, thinking on | (cached) | 4.8 | 0.7 s | 426 s | 15.4 GB | **No**: used up the 2,048-token output limit thinking, never answered |
| qwen2.5vl:7b | Short JSON (includes 6.6 s model load) | 101 | 8.6 | 6.9 s | 7.6 s | 13.0 GB | Yes |
| qwen2.5vl:7b | Long, JSON mode | 148 | 6.3 | 34.0 s | 49.8 s | 13.3 GB | **No**: column x values shifted, row count 157 |
| qwen2.5vl:7b | Vision | 89 (1,122 tok incl. image) | 6.9 | 12.7 s | **37.5 s** | 14.0 GB | **Partly**: title, table, bar chart and 4×3 table all correct; bounding boxes wrong (chart x up to 989 on an 800 px image); answer w*****d in a ```json code fence |

\* This run reused the cached prompt from the run before it. In practice, a new 5k-token prompt takes about 41 s before the first token.

An earlier test with an 8,820-token prompt was invalid. It exceeded the 8,192-token context, and **Ollama silently cut it to 4,098 tokens, keeping only the end**. That removed the instructions at the top, and the model produced 4,000 tokens of unrelated text over 14 minutes. The app must avoid this (see the *Notes for the app developer* section).

## Endpoint tests (OpenAI-compatible API)

| Call | Time | Valid JSON | Thinking? |
|---|---|---|---|
| `/v1/chat/completions` qwen3, default | 28.3 s | yes | yes (601 chars) |
| `/v1` qwen3, `/no_think` added to the prompt | 27.8 s | yes | **yes**: does not work in Ollama 0.40.21 |
| `/v1` qwen3, `"reasoning_effort": "none"` | **1.0 s** | yes | **no** |
| `/v1` qwen3, `response_format: {"type":"json_object"}` + `/no_think` | 20.6 s | yes | yes |
| `/api/chat` qwen3, `"think": false, "format": "json"` (native) | **1.0 s** | yes | no |
| `/v1` qwen2.5vl, `response_format json_objec********** (incl. model switch) | yes | n/a |

The `curl.exe` test from the setup doc also returned a valid `chat.completion` with `{"ok": true}`.

## Settings for the app

```
MODEL_BASE_URL=http://192.168.1.28:11434/v1
MODEL_NAME=qwen3:8b
MODEL_VISION_NAME=qwen2.5vl:7b
```

## Notes for the app developer

1. **Always switch thinking off for qwen3.** On `/v1` send `"reasoning_effort": "none"`; on native `/api/chat` send `"think": false`. With thinking on, replies are 20–50× slower and can fail to produce any answer at all.
2. **Force JSON.** Use `response_format: {"type": "json_object"}` on `/v1` or `"format": "json"` on `/api/chat`. Still parse and validate the result. Remove ```json code fences if JSON mode is off.
3. **Prompt size:** prompt plus output must fit in 8,192 tokens. Keep prompts **under about 6,000 tokens**. Coordinate-heavy text uses about 4–5 tokens per word. A prompt over the limit is silently cut from the start, so the instructions are lost. Put the instructions at the **end** of the prompt as well, and split large pages into chunks.
4. **Speed:** the model reads prompts at about 120–150 tok/s and writes output at about 5–8 tok/s. A 5k-token page prompt takes about 40 s before the first output token.
   - Show a progress state in the UI.
   - Use HTTP timeouts of at least 120 s.
   - Cap the output length (`max_tokens`), for example at 512.
5. **One request at a time** (`NUM_PARALLEL=1`). Queue requests in the app.
6. **Model switching:** only one model fits in RAM. Switching between text and vision unloads one model and loads the other, which costs about 7 s or more. Group vision requests together.
7. **Accuracy:** on the long table test, qwen3 found the columns correctly but miscounted rows and included footer lines in the table. Where possible, let the model classify structure (columns, header, region types) and **compute counts and coordinates in code**, rather than trusting the model's numbers.

## Recommendation: vision or text only

**Use text/structure with `qwen3:8b` as the main path. Use the vision model only for optional classification, not for page analysis that depends on coordinates.**

- The vision model identified the regions, the table shape and the chart type correctly in about 38 s per page (plus about 7 s if the text model was loaded).
- However, its bounding boxes were wrong: positions were scaled and outside the image. It also did worse than qwen3 on the text-only table test.
- On this CPU-only PC, with RAM nearly full, a 40–50 s vision call per page is usable for occasional questions like "what type of chart is this?" or "is this region a table?". It is too slow and imprecise for layout extraction across many pages.
- This is based on one synthetic image. If vision matters, test it on 5–10 real pages before relying on it.

## Failures and changes beyond the steps

- **Failed, then redone:** the first long-prompt test (8,820 tokens) was silently truncated and was redone with a 5,016-token prompt. The 8,820-token promp*****elf was not retried, because it is over the context limit by design.
- **Inaccurate:** the RAM figures from the first benchmark run were wrong, because they measured only Ollama's process memory. The measurement was switched to total system RAM in use.
- **Changes outside the steps:** none. No sleep or power settings were changed, and nothing else system-wide was changed beyond the steps.
- **RAM headroom is near zero** with a model loaded (about 15.3 of 15.5 GB in use). `OLLAMA_CONTEXT_LENGTH` should stay at 8192. Closing VS Code, Edge and other apps on this PC frees about 1–2 GB and reduces the risk of slowdowns from memory being swapped to disk. Upgrading to 32 GB RAM would make this setup comfortable.

## Still to do by hand

1. **Reserve 192.168.1.28 for this PC in the router** (a DHCP reservation for the Wi-Fi adapter's MAC address).
2. **Test from the app PC**, which is the real firewall test. Run this on the other PC:
   `curl http://192.168.1.28:11434/api/tags`
   It should return JSON listing both models.
3. **Sleep settings:** none needed. On mains power, sleep and hibernate are set to Never; sleep is 10 minutes only on battery.
4. **After a reboot**, Ollama starts only once ADMIN signs in. If the PC must serve models unattended after reboots, either set up auto-logon or run Ollama as a service. Neither is configured.
5. **Optional:** Wi-Fi works, but wired Ethernet would give more stable latency.
