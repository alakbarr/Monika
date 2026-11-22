import re
from bs4 import BeautifulSoup


def get_ticks(soup):
    return [
        a.get_text().strip()
        for a in soup.find_all("a", class_=lambda c: c and "cursor-pointer" in c and "hover:underline" in c)
    ]


# 1. Intelligence
with open("AA_Inteligence_Index.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
intel_ticks = get_ticks(soup)
intel_data = dict(zip(intel_ticks, [t.get_text().strip() for t in soup.find_all("text")]))

# 2. Finance
with open("AA_Finance_and_Accounting_Index.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
fin_ticks = get_ticks(soup)
fin_data = dict(zip(fin_ticks, [t.get_text().strip() for t in soup.find_all("text")]))

# 3. Strategy & Ops
with open("AA_Strategy_and_Ops_Index.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
strat_ticks = get_ticks(soup)
strat_data = dict(zip(strat_ticks, [t.get_text().strip() for t in soup.find_all("text")]))

# 4. Economic
with open("AA_Economic_Index.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
econ_ticks = get_ticks(soup)
econ_data = dict(zip(econ_ticks, [t.get_text().strip() for t in soup.find_all("text")]))

# 5. Speed
with open("AA_Output_Speed.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
speed_ticks = get_ticks(soup)
speed_data = dict(zip(speed_ticks, [t.get_text().strip() for t in soup.find_all("text")]))

# 6. Pricing (Input, Cached, Output)
with open("AA_Pricing.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
pricing_ticks = get_ticks(soup)
pricing_texts = [t.get_text().strip() for t in soup.find_all("text")]
n = len(pricing_ticks)
pricing_cached = dict(zip(pricing_ticks, pricing_texts[:n]))
pricing_input = dict(zip(pricing_ticks, pricing_texts[n : 2 * n]))
pricing_output = dict(zip(pricing_ticks, pricing_texts[2 * n : 3 * n]))

# 7. Latency
with open("AA_Latency.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
latency_ticks = get_ticks(soup)
latency_label_list = soup.find_all("g", class_=lambda c: c and "recharts-label-list" in c)[1]
latency_data = dict(zip(latency_ticks, [t.get_text().strip() for t in latency_label_list.find_all("text")]))

# 8. End-to-End
with open("AA_End-to-End_Response_Time.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
e2e_ticks = get_ticks(soup)
e2e_label_list = soup.find_all("g", class_=lambda c: c and "recharts-label-list" in c)[2]
e2e_data = dict(zip(e2e_ticks, [t.get_text().strip() for t in e2e_label_list.find_all("text")]))

# 9. Output Tokens per Task
with open("AA_Output_Tokens_per_Task.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
tokens_ticks = get_ticks(soup)
tokens_label_list = soup.find_all("g", class_=lambda c: c and "recharts-label-list" in c)[1]
tokens_data = dict(zip(tokens_ticks, [t.get_text().strip() for t in tokens_label_list.find_all("text")]))

# 10. Cost per Task
with open("AA_Cost_per_Task.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f.read(), "html.parser")
cost_ticks = get_ticks(soup)
cost_label_list = soup.find_all("g", class_=lambda c: c and "recharts-label-list" in c)[4]
cost_data = dict(zip(cost_ticks, [t.get_text().strip() for t in cost_label_list.find_all("text")]))

# --- USER UPDATES ---
# Gemini 2.5 Pro
fin_data["Gemini 2.5 Pro"] = "17"

# Gemini 3.1 Flash-Lite
pricing_input["Gemini 3.1 Flash-Lite"] = "0.25"
pricing_cached["Gemini 3.1 Flash-Lite"] = "0.025"
pricing_output["Gemini 3.1 Flash-Lite"] = "1.5"
cost_data["Gemini 3.1 Flash-Lite"] = "$0.04"
e2e_data["Gemini 3.1 Flash-Lite"] = "7.8"
speed_data["Gemini 3.1 Flash-Lite"] = "250"
latency_data["Gemini 3.1 Flash-Lite"] = "5.8"
tokens_data["Gemini 3.1 Flash-Lite"] = "12k"
intel_data["Gemini 3.1 Flash-Lite"] = "16"

all_files_ticks = [
    intel_ticks,
    fin_ticks,
    econ_ticks,
    strat_ticks,
    speed_ticks,
    pricing_ticks,
    latency_ticks,
    e2e_ticks,
    tokens_ticks,
    cost_ticks,
]

ordered_models = []
seen = set()
for t_list in all_files_ticks:
    for m in t_list:
        if m not in seen:
            seen.add(m)
            ordered_models.append(m)


def parse_model_info(name):
    p = "Unknown"
    if name.startswith("Claude"):
        p = "Anthropic"
    elif name.startswith("GPT"):
        p = "OpenAI"
    elif name.startswith("Gemini"):
        p = "Google"
    elif name.startswith("Grok"):
        p = "xAI"
    elif name.startswith("DeepSeek"):
        p = "DeepSeek"
    elif name.startswith("GLM"):
        p = "Zhipu AI"
    elif name.startswith("Kimi"):
        p = "Moonshot AI"
    elif name.startswith("MiniMax"):
        p = "MiniMax"
    elif name.startswith("MiMo"):
        p = "Xiaomi"
    elif name.startswith("Muse"):
        p = "Meta"
    elif name.startswith("Qwen"):
        p = "Alibaba"
    elif name.startswith("Step"):
        p = "StepFun"

    match = re.search(r"^(.*?)\s*\((.*?)\)$", name)
    if match and any(lvl in match.group(2) for lvl in ["high", "low", "max", "medium", "fallback"]):
        m = match.group(1).strip()
        t = match.group(2).strip()
    else:
        m = name
        t = ""

    return p, m, t


rows = []
deleted_models = []

for full_name in ordered_models:
    # Rule 1: Delete GPT-5.5
    if "GPT-5.5" in full_name:
        deleted_models.append((full_name, "Dihapus (permintaan eksplisit GPT-5.5)"))
        continue

    metrics = {
        "input": pricing_input.get(full_name, ""),
        "input_cached": pricing_cached.get(full_name, ""),
        "output": pricing_output.get(full_name, ""),
        "cost_per_task": cost_data.get(full_name, ""),
        "output_token_per_task": tokens_data.get(full_name, ""),
        "speed": speed_data.get(full_name, ""),
        "latency": latency_data.get(full_name, ""),
        "e2e_time": e2e_data.get(full_name, ""),
        "aa_intel": intel_data.get(full_name, ""),
        "aa_fin": fin_data.get(full_name, ""),
        "aa_strat": strat_data.get(full_name, ""),
        "aa_econ": econ_data.get(full_name, ""),
    }

    missing = [k for k, v in metrics.items() if not v or v == "-"]

    # Keep only if all metric fields are complete
    if not missing:
        provider, model_clean, thinking = parse_model_info(full_name)
        rows.append(
            {"full_name": full_name, "provider": provider, "model": model_clean, "thinking_level": thinking, **metrics}
        )
    else:
        deleted_models.append((full_name, f"Data tidak lengkap: missing {missing}"))

lines = []
lines.append("<!DOCTYPE html>")
lines.append('<html lang="id">')
lines.append("<head>")
lines.append('<meta charset="UTF-8">')
lines.append('<meta name="viewport" content="width=device-width, initial-scale=1.0">')
lines.append("<title>Artificial Analysis AI Models Benchmark</title>")
lines.append("<style>")
lines.append("""  * {
    box-sizing: border-box;
  }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    margin: 20px;
    background-color: #f8fafc;
    color: #0f172a;
  }
  .header-container {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    margin-bottom: 14px;
    flex-wrap: wrap;
    gap: 12px;
  }
  h1 {
    font-size: 1.4rem;
    margin: 0 0 4px 0;
    color: #0f172a;
  }
  .sub {
    font-size: 0.825rem;
    color: #64748b;
    margin: 0;
  }
  .search-box {
    padding: 7px 12px;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    font-size: 0.85rem;
    width: 260px;
    outline: none;
    transition: border-color 0.15s;
  }
  .search-box:focus {
    border-color: #3b82f6;
    box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.15);
  }
  .table-container {
    overflow-x: auto;
    background: #ffffff;
    border-radius: 8px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.06), 0 1px 2px rgba(0,0,0,0.04);
    border: 1px solid #e2e8f0;
    max-height: 82vh;
  }
  table {
    border-collapse: collapse;
    width: 100%;
    font-size: 0.8rem;
    white-space: nowrap;
  }
  thead th {
    background-color: #f1f5f9;
    color: #334155;
    font-weight: 600;
    text-align: left;
    padding: 10px 12px;
    border-bottom: 2px solid #cbd5e1;
    position: sticky;
    top: 0;
    z-index: 2;
    cursor: pointer;
    user-select: none;
  }
  thead th:hover {
    background-color: #e2e8f0;
  }
  thead th.sort-asc::after {
    content: " ▲";
    font-size: 0.65rem;
  }
  thead th.sort-desc::after {
    content: " ▼";
    font-size: 0.65rem;
  }
  tbody td {
    padding: 7px 12px;
    border-bottom: 1px solid #f1f5f9;
  }
  tbody tr:hover {
    background-color: #f8fafc;
  }
  .num {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .score {
    text-align: right;
    font-weight: 600;
    color: #1e293b;
    font-variant-numeric: tabular-nums;
  }
  .badge {
    display: inline-block;
    padding: 2px 6px;
    border-radius: 4px;
    font-size: 0.725rem;
    background-color: #f1f5f9;
    color: #475569;
    border: 1px solid #e2e8f0;
  }
  .empty {
    color: #cbd5e1;
    text-align: center;
    font-size: 0.75rem;
  }""")
lines.append("</style>")
lines.append("</head>")
lines.append("<body>")
lines.append('<div class="header-container">')
lines.append("  <div>")
lines.append("    <h1>AI Models Benchmark Table</h1>")
lines.append(
    f'    <p class="sub">Data diekstrak dari Artificial Analysis. Total model: {len(rows)} | Klik judul kolom untuk mengurutkan.</p>'
)
lines.append("  </div>")
lines.append(
    '  <input type="text" id="searchInput" class="search-box" placeholder="Cari model atau provider..." onkeyup="filterTable()">'
)
lines.append("</div>")
lines.append('<div class="table-container">')
lines.append('<table id="benchmarkTable">')
lines.append("<thead>")
lines.append("<tr>")
lines.append("  <th onclick=\"sortTable(0, 'str')\">Provider</th>")
lines.append("  <th onclick=\"sortTable(1, 'str')\">Model</th>")
lines.append("  <th onclick=\"sortTable(2, 'str')\">Thinking Level</th>")
lines.append('  <th class="num" onclick="sortTable(3, \'num\')">Input</th>')
lines.append('  <th class="num" onclick="sortTable(4, \'num\')">Input (Cached)</th>')
lines.append('  <th class="num" onclick="sortTable(5, \'num\')">Output</th>')
lines.append('  <th class="num" onclick="sortTable(6, \'num\')">Cost per Task</th>')
lines.append('  <th class="num" onclick="sortTable(7, \'num\')">Output Token per Task</th>')
lines.append('  <th class="num" onclick="sortTable(8, \'num\')">Speed (Token per Second)</th>')
lines.append('  <th class="num" onclick="sortTable(9, \'num\')">Latency</th>')
lines.append('  <th class="num" onclick="sortTable(10, \'num\')">End-to-End Response Time</th>')
lines.append('  <th class="num" onclick="sortTable(11, \'num\')">AA Intelligence Index</th>')
lines.append('  <th class="num" onclick="sortTable(12, \'num\')">AA Finance and Accounting Index</th>')
lines.append('  <th class="num" onclick="sortTable(13, \'num\')">AA Strategy and Operation Index</th>')
lines.append('  <th class="num" onclick="sortTable(14, \'num\')">AA Economic Index</th>')
lines.append("</tr>")
lines.append("</thead>")
lines.append("<tbody>")


def cell(val, is_score=False, is_badge=False):
    if not val:
        return '<td class="empty">-</td>'
    if is_badge:
        return f'<td><span class="badge">{val}</span></td>'
    if is_score:
        return f'<td class="num"><span class="score">{val}</span></td>'
    return f'<td class="num">{val}</td>'


for r in rows:
    lines.append("<tr>")
    lines.append(f"  <td>{r['provider']}</td>")
    lines.append(f"  <td><strong>{r['model']}</strong></td>")
    lines.append(f"  {cell(r['thinking_level'], is_badge=True)}")
    lines.append(f"  {cell(r['input'])}")
    lines.append(f"  {cell(r['input_cached'])}")
    lines.append(f"  {cell(r['output'])}")
    lines.append(f"  {cell(r['cost_per_task'])}")
    lines.append(f"  {cell(r['output_token_per_task'])}")
    lines.append(f"  {cell(r['speed'])}")
    lines.append(f"  {cell(r['latency'])}")
    lines.append(f"  {cell(r['e2e_time'])}")
    lines.append(f"  {cell(r['aa_intel'], is_score=True)}")
    lines.append(f"  {cell(r['aa_fin'], is_score=True)}")
    lines.append(f"  {cell(r['aa_strat'], is_score=True)}")
    lines.append(f"  {cell(r['aa_econ'], is_score=True)}")
    lines.append("</tr>")

lines.append("</tbody>")
lines.append("</table>")
lines.append("</div>")

lines.append("""<script>
let sortDirections = {};

function cleanVal(v, type) {
  if (!v || v === "-") return type === "num" ? -999999 : "";
  v = v.trim();
  if (type === "num") {
    let mult = 1;
    if (v.endsWith("k") || v.endsWith("K")) {
      mult = 1000;
      v = v.slice(0, -1);
    }
    v = v.replace(/[^0-9.-]/g, "");
    let n = parseFloat(v);
    return isNaN(n) ? -999999 : n * mult;
  }
  return v.toLowerCase();
}

function sortTable(colIndex, type) {
  const table = document.getElementById("benchmarkTable");
  const tbody = table.querySelector("tbody");
  const rows = Array.from(tbody.querySelectorAll("tr"));
  const ths = table.querySelectorAll("thead th");

  const currentDir = sortDirections[colIndex] === "asc" ? "desc" : "asc";
  sortDirections = {};
  sortDirections[colIndex] = currentDir;

  ths.forEach(th => th.classList.remove("sort-asc", "sort-desc"));
  ths[colIndex].classList.add(currentDir === "asc" ? "sort-asc" : "sort-desc");

  rows.sort((a, b) => {
    const aText = a.cells[colIndex].textContent;
    const bText = b.cells[colIndex].textContent;
    const aVal = cleanVal(aText, type);
    const bVal = cleanVal(bText, type);

    if (aVal < bVal) return currentDir === "asc" ? -1 : 1;
    if (aVal > bVal) return currentDir === "asc" ? 1 : -1;
    return 0;
  });

  rows.forEach(r => tbody.appendChild(r));
}

function filterTable() {
  const q = document.getElementById("searchInput").value.toLowerCase();
  const rows = document.querySelectorAll("#benchmarkTable tbody tr");
  rows.forEach(r => {
    const text = r.textContent.toLowerCase();
    r.style.display = text.includes(q) ? "" : "none";
  });
}
</script>""")

lines.append("</body>")
lines.append("</html>")

with open("benchmark_table.html", "w", encoding="utf-8") as f:
    f.write("\n".join(lines))

print(f"Done! Successfully updated benchmark_table.html with {len(rows)} models.")
