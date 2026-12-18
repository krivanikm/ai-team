import json
import subprocess
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root.parent))
from keycheck import load_key

try:
    key = load_key()
except ValueError as error:
    raise SystemExit(str(error)) from error

state = subprocess.check_output([root / "status.sh"], text=True).strip()
if not state.startswith("up "):
    raise SystemExit("down")
url = state.split()[1]


def api(path, **data):
    cmd = ["curl", "-qfsS", "--max-time", "110", "-H", "@-", url + "/v1/" + path]
    if data:
        cmd += ["--json", json.dumps(dict(model="gpt-oss-20b", temperature=0, **data))]
    result = subprocess.check_output(cmd, input=f"Authorization: Bearer {key}\n", text=True)
    return json.loads(result)


print("models:", [m["id"] for m in api("models")["data"]])
tool = {
    "name": "get_weather",
    "description": "Retrieve the current weather in a city",
    "parameters": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
}
response = api(
    "chat/completions",
    messages=[{"role": "user", "content": "Call get_weather for Paris now."}],
    tools=[{"type": "function", "function": tool}],
    max_tokens=512,
)
choice = response["choices"][0]
call = choice["message"]["tool_calls"][0]["function"]
if (
    choice["finish_reason"] != "tool_calls"
    or call["name"] != tool["name"]
    or json.loads(call["arguments"])["city"] != "Paris"
):
    raise SystemExit("Invalid tool call")
print("tool_call:", call)
result = api(
    "chat/completions",
    messages=[{"role": "user", "content": "Count from 1 to 300 in order, one number per line."}],
    max_tokens=256,
    timings_per_token=True,
)
t = result["timings"]
print(f'{t["predicted_n"]} tokens, {t["predicted_per_second"]:.2f} tok/s', flush=True)
subprocess.run(
    ["colab", "exec", "-s", "cloud-llm-t4"],
    input="""%%bash
grep -E 'n_ctx_slot = 32768|n_ctx_per_seq|offloaded [0-9]+/[0-9]+ layers' /content/server.log
nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv
""",
    text=True,
    check=True,
)
