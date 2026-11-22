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

# USER OVERRIDES
fin_data["Gemini 2.5 Pro"] = "17"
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


models_list = []

for full_name in ordered_models:
    if "GPT-5.5" in full_name:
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
    if missing:
        continue

    provider, model_clean, thinking = parse_model_info(full_name)

    econ_val = float(metrics["aa_econ"])
    fin_val = float(metrics["aa_fin"])
    strat_val = float(metrics["aa_strat"])
    intel_val = float(metrics["aa_intel"])

    # 35% economic, 30% finance and accounting, 25% strategy and ops, 10% general intelligence
    weighted_score = round(0.35 * econ_val + 0.30 * fin_val + 0.25 * strat_val + 0.10 * intel_val, 2)

    cost_num = float(metrics["cost_per_task"].replace("$", "").replace(",", ""))
    efficiency = round(weighted_score / cost_num, 2) if cost_num > 0 else 0
    e2e_num = float(metrics["e2e_time"])

    models_list.append(
        {
            "full_name": full_name,
            "provider": provider,
            "model": model_clean,
            "thinking_level": thinking,
            "weighted_score": weighted_score,
            "efficiency": efficiency,
            "cost_num": cost_num,
            "e2e_num": e2e_num,
            **metrics,
        }
    )

# --- 3 CLASSIFICATIONS (TOP 50, HIGHLIGHT 15) ---
top50_smartest = sorted(models_list, key=lambda x: x["weighted_score"], reverse=True)[:50]
table1_data = sorted(top50_smartest, key=lambda x: x["cost_num"])

top50_fastest = sorted(models_list, key=lambda x: x["e2e_num"])[:50]
table2_data = sorted(top50_fastest, key=lambda x: x["weighted_score"], reverse=True)

table3_data = sorted(models_list, key=lambda x: x["efficiency"], reverse=True)[:50]

# --- HTML GENERATION ---
html_lines = []
html_lines.append("<!DOCTYPE html>")
html_lines.append('<html lang="id">')
html_lines.append("<head>")
html_lines.append('<meta charset="UTF-8">')
html_lines.append('<meta name="viewport" content="width=device-width, initial-scale=1.0">')
html_lines.append("<title>Artificial Analysis AI Models Benchmark</title>")
html_lines.append("<style>")
html_lines.append("""  * {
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
    margin-bottom: 16px;
    flex-wrap: wrap;
    gap: 12px;
  }
  h1 {
    font-size: 1.45rem;
    margin: 0 0 4px 0;
    color: #0f172a;
  }
  .sub {
    font-size: 0.825rem;
    color: #64748b;
    margin: 0;
  }
  .search-box {
    padding: 8px 12px;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    font-size: 0.85rem;
    width: 260px;
    outline: none;
    transition: border-color 0.15s;
    background: #ffffff;
  }
  .search-box:focus {
    border-color: #3b82f6;
    box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.15);
  }
  /* Tabs */
  .tabs {
    display: flex;
    gap: 8px;
    margin-bottom: 16px;
    border-bottom: 2px solid #e2e8f0;
    padding-bottom: 2px;
    flex-wrap: wrap;
  }
  .tab-btn {
    background: none;
    border: none;
    padding: 8px 16px;
    font-size: 0.875rem;
    font-weight: 600;
    color: #64748b;
    cursor: pointer;
    border-radius: 6px 6px 0 0;
    transition: all 0.15s;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .tab-btn:hover {
    color: #0f172a;
    background: #f1f5f9;
  }
  .tab-btn.active {
    color: #2563eb;
    border-bottom: 2px solid #2563eb;
    margin-bottom: -4px;
    background: #ffffff;
  }
  .tab-content {
    display: none;
  }
  .tab-content.active {
    display: block;
  }
  /* Classification Info Box */
  .info-box {
    padding: 10px 14px;
    border-radius: 6px;
    margin-bottom: 12px;
    font-size: 0.825rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
  }
  .info-1 { background-color: #eff6ff; border: 1px solid #bfdbfe; color: #1e40af; }
  .info-2 { background-color: #f0fdf4; border: 1px solid #bbf7d0; color: #166534; }
  .info-3 { background-color: #faf5ff; border: 1px solid #e9d5ff; color: #6b21a8; }

  .table-container {
    overflow-x: auto;
    background: #ffffff;
    border-radius: 8px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.06), 0 1px 2px rgba(0,0,0,0.04);
    border: 1px solid #e2e8f0;
    max-height: 80vh;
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
    content: " [asc]";
    font-size: 0.65rem;
  }
  thead th.sort-desc::after {
    content: " [desc]";
    font-size: 0.65rem;
  }
  tbody td {
    padding: 7px 12px;
    border-bottom: 1px solid #f1f5f9;
  }
  tbody tr:hover {
    background-color: #f8fafc;
  }
  /* Highlight Top 15 */
  tr.highlight-top15 {
    background-color: #ecfdf5 !important;
  }
  tr.highlight-top15:hover {
    background-color: #d1fae5 !important;
  }
  .rank-badge {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 9999px;
    font-size: 0.725rem;
    font-weight: 700;
    text-align: center;
  }
  .rank-top15 {
    background-color: #10b981;
    color: #ffffff;
  }
  .rank-other {
    background-color: #e2e8f0;
    color: #64748b;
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
  .score-weighted {
    text-align: right;
    font-weight: 700;
    color: #2563eb;
    font-variant-numeric: tabular-nums;
  }
  .score-efficiency {
    text-align: right;
    font-weight: 700;
    color: #059669;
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
html_lines.append("</style>")
html_lines.append("</head>")
html_lines.append("<body>")

html_lines.append('<div class="header-container">')
html_lines.append("  <div>")
html_lines.append("    <h1>Artificial Analysis AI Models Benchmark</h1>")
html_lines.append(
    f'    <p class="sub">Total Model: {len(models_list)} (100% lengkap) | Weighted Score: 35% Econ + 30% Fin + 25% Strat + 10% Intel | Cost-Intelligence Efficient: Score / Cost per Task</p>'
)
html_lines.append("  </div>")
html_lines.append(
    '  <input type="text" id="searchInput" class="search-box" placeholder="Cari model atau provider..." onkeyup="filterActiveTable()">'
)
html_lines.append("</div>")

# Tabs header (No emoticons, no '(Top 50, Highlight 15)')
html_lines.append('<div class="tabs">')
html_lines.append(
    f'  <button class="tab-btn active" onclick="switchTab(\'main\')">Tabel Utama ({len(models_list)} Model)</button>'
)
html_lines.append(
    '  <button class="tab-btn" onclick="switchTab(\'smart_cheap\')">1. Tercerdas & Biaya Terendah</button>'
)
html_lines.append('  <button class="tab-btn" onclick="switchTab(\'fast_smart\')">2. Tercepat & Cerdas</button>')
html_lines.append('  <button class="tab-btn" onclick="switchTab(\'efficiency\')">3. Paling Efisien</button>')
html_lines.append("</div>")


def cell(val, is_score=False, is_badge=False, is_weighted=False, is_eff=False):
    if val is None or val == "" or val == "-":
        return '<td class="empty">-</td>'
    if is_badge:
        return f'<td><span class="badge">{val}</span></td>'
    if is_weighted:
        return f'<td class="num"><span class="score-weighted">{val}</span></td>'
    if is_eff:
        return f'<td class="num"><span class="score-efficiency">{val}</span></td>'
    if is_score:
        return f'<td class="num"><span class="score">{val}</span></td>'
    return f'<td class="num">{val}</td>'


# --- TAB 1: MAIN TABLE ---
html_lines.append('<div id="tab-main" class="tab-content active">')
html_lines.append('<div class="table-container">')
html_lines.append('<table id="tableMain">')
html_lines.append("<thead>")
html_lines.append("<tr>")
html_lines.append("  <th onclick=\"sortTable('tableMain', 0, 'str')\">Provider</th>")
html_lines.append("  <th onclick=\"sortTable('tableMain', 1, 'str')\">Model</th>")
html_lines.append("  <th onclick=\"sortTable('tableMain', 2, 'str')\">Thinking Level</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 3, 'num')\">Weighted Score</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 4, 'num')\">Cost-Intelligence Efficient</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 5, 'num')\">Cost per Task</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 6, 'num')\">End-to-End Response Time</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 7, 'num')\">Speed (Token per Second)</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 8, 'num')\">Latency</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 9, 'num')\">Output Token per Task</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 10, 'num')\">Input</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 11, 'num')\">Input (Cached)</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 12, 'num')\">Output</th>")
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 13, 'num')\">AA Economic Index</th>")
html_lines.append(
    "  <th class=\"num\" onclick=\"sortTable('tableMain', 14, 'num')\">AA Finance and Accounting Index</th>"
)
html_lines.append(
    "  <th class=\"num\" onclick=\"sortTable('tableMain', 15, 'num')\">AA Strategy and Operation Index</th>"
)
html_lines.append("  <th class=\"num\" onclick=\"sortTable('tableMain', 16, 'num')\">AA Intelligence Index</th>")
html_lines.append("</tr>")
html_lines.append("</thead>")
html_lines.append("<tbody>")

for r in models_list:
    ws_str = f"{r['weighted_score']:.2f}"
    eff_str = f"{r['efficiency']:.2f}"
    html_lines.append("<tr>")
    html_lines.append(f"  <td>{r['provider']}</td>")
    html_lines.append(f"  <td><strong>{r['model']}</strong></td>")
    html_lines.append(f"  {cell(r['thinking_level'], is_badge=True)}")
    html_lines.append(f"  {cell(ws_str, is_weighted=True)}")
    html_lines.append(f"  {cell(eff_str, is_eff=True)}")
    html_lines.append(f"  {cell(r['cost_per_task'])}")
    html_lines.append(f"  {cell(r['e2e_time'])}")
    html_lines.append(f"  {cell(r['speed'])}")
    html_lines.append(f"  {cell(r['latency'])}")
    html_lines.append(f"  {cell(r['output_token_per_task'])}")
    html_lines.append(f"  {cell(r['input'])}")
    html_lines.append(f"  {cell(r['input_cached'])}")
    html_lines.append(f"  {cell(r['output'])}")
    html_lines.append(f"  {cell(r['aa_econ'], is_score=True)}")
    html_lines.append(f"  {cell(r['aa_fin'], is_score=True)}")
    html_lines.append(f"  {cell(r['aa_strat'], is_score=True)}")
    html_lines.append(f"  {cell(r['aa_intel'], is_score=True)}")
    html_lines.append("</tr>")

html_lines.append("</tbody>")
html_lines.append("</table>")
html_lines.append("</div>")
html_lines.append("</div>")


def render_classification_tab(tab_id, title_info, info_class, table_id, data_rows):
    lines = []
    lines.append(f'<div id="tab-{tab_id}" class="tab-content">')
    lines.append(f'<div class="info-box {info_class}">{title_info}</div>')
    lines.append('<div class="table-container">')
    lines.append(f'<table id="{table_id}">')
    lines.append("<thead>")
    lines.append("<tr>")
    lines.append(f"  <th onclick=\"sortTable('{table_id}', 0, 'num')\">Rank</th>")
    lines.append(f"  <th onclick=\"sortTable('{table_id}', 1, 'str')\">Provider</th>")
    lines.append(f"  <th onclick=\"sortTable('{table_id}', 2, 'str')\">Model</th>")
    lines.append(f"  <th onclick=\"sortTable('{table_id}', 3, 'str')\">Thinking Level</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 4, 'num')\">Weighted Score</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 5, 'num')\">Cost per Task</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 6, 'num')\">Cost-Intelligence Efficient</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 7, 'num')\">End-to-End Response Time</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 8, 'num')\">Speed (Tokens/s)</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 9, 'num')\">Input / Output ($/M)</th>")
    lines.append(f"  <th class=\"num\" onclick=\"sortTable('{table_id}', 10, 'num')\">Econ / Fin / Strat / Intel</th>")
    lines.append("</tr>")
    lines.append("</thead>")
    lines.append("<tbody>")

    for i, r in enumerate(data_rows):
        is_top15 = i < 15
        tr_class = ' class="highlight-top15"' if is_top15 else ""
        badge_class = "rank-top15" if is_top15 else "rank-other"
        rank_badge = f'<span class="rank-badge {badge_class}">#{i + 1}</span>'
        ws_str = f"{r['weighted_score']:.2f}"
        eff_str = f"{r['efficiency']:.2f}"
        e2e_str = f"{r['e2e_time']}s"

        lines.append(f"<tr{tr_class}>")
        lines.append(f"  <td>{rank_badge}</td>")
        lines.append(f"  <td>{r['provider']}</td>")
        lines.append(f"  <td><strong>{r['model']}</strong></td>")
        lines.append(f"  {cell(r['thinking_level'], is_badge=True)}")
        lines.append(f"  {cell(ws_str, is_weighted=True)}")
        lines.append(f"  {cell(r['cost_per_task'])}")
        lines.append(f"  {cell(eff_str, is_eff=True)}")
        lines.append(f"  {cell(e2e_str)}")
        lines.append(f"  {cell(r['speed'])}")
        lines.append(f'  <td class="num">{r["input"]} / {r["output"]}</td>')
        lines.append(
            f'  <td class="num"><span class="score">{r["aa_econ"]}</span> / <span class="score">{r["aa_fin"]}</span> / <span class="score">{r["aa_strat"]}</span> / <span class="score">{r["aa_intel"]}</span></td>'
        )
        lines.append("</tr>")

    lines.append("</tbody>")
    lines.append("</table>")
    lines.append("</div>")
    lines.append("</div>")
    return "\n".join(lines)


# --- TAB 2: SMART & CHEAP ---
html_lines.append(
    render_classification_tab(
        tab_id="smart_cheap",
        title_info="<strong>Klasifikasi 1: Model Tercerdas dengan Biaya Terendah.</strong> 50 model Weighted Score tertinggi, diurutkan berdasarkan Cost per Task terendah. 15 model terbaik disorot.",
        info_class="info-1",
        table_id="tableSmartCheap",
        data_rows=table1_data,
    )
)

# --- TAB 3: FAST & SMART ---
html_lines.append(
    render_classification_tab(
        tab_id="fast_smart",
        title_info="<strong>Klasifikasi 2: Model Tercepat dengan Kecerdasan Tertinggi.</strong> 50 model tercepat (End-to-End Response Time), diurutkan berdasarkan Weighted Score tertinggi. 15 model terbaik disorot.",
        info_class="info-2",
        table_id="tableFastSmart",
        data_rows=table2_data,
    )
)

# --- TAB 4: EFFICIENCY ---
html_lines.append(
    render_classification_tab(
        tab_id="efficiency",
        title_info="<strong>Klasifikasi 3: Model Paling Efisien.</strong> Diurutkan dari rasio Weighted Score / Cost per Task tertinggi. 15 model terbaik disorot.",
        info_class="info-3",
        table_id="tableEfficiency",
        data_rows=table3_data,
    )
)

# Javascript for Tab switching, sorting, and search
html_lines.append("""<script>
let sortDirections = {};

function switchTab(tabId) {
  document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
  document.querySelectorAll('.tab-content').forEach(content => content.classList.remove('active'));

  const targetBtn = Array.from(document.querySelectorAll('.tab-btn')).find(b => b.getAttribute('onclick').includes(tabId));
  if (targetBtn) targetBtn.classList.add('active');

  const targetContent = document.getElementById('tab-' + tabId);
  if (targetContent) targetContent.classList.add('active');

  filterActiveTable();
}

function cleanVal(v, type) {
  if (!v || v === "-") return type === "num" ? -999999 : "";
  v = v.trim();
  if (type === "num") {
    let mult = 1;
    if (v.endsWith("k") || v.endsWith("K")) {
      mult = 1000;
      v = v.slice(0, -1);
    }
    if (v.includes("/")) {
      v = v.split("/")[0].trim();
    }
    v = v.replace(/[^0-9.-]/g, "");
    let n = parseFloat(v);
    return isNaN(n) ? -999999 : n * mult;
  }
  return v.toLowerCase();
}

function sortTable(tableId, colIndex, type) {
  const table = document.getElementById(tableId);
  if (!table) return;
  const tbody = table.querySelector("tbody");
  const rows = Array.from(tbody.querySelectorAll("tr"));
  const ths = table.querySelectorAll("thead th");

  const key = tableId + "_" + colIndex;
  const currentDir = sortDirections[key] === "asc" ? "desc" : "asc";
  sortDirections = {};
  sortDirections[key] = currentDir;

  ths.forEach(th => th.classList.remove("sort-asc", "sort-desc"));
  if (ths[colIndex]) ths[colIndex].classList.add(currentDir === "asc" ? "sort-asc" : "sort-desc");

  rows.sort((a, b) => {
    const aText = a.cells[colIndex] ? a.cells[colIndex].textContent : "";
    const bText = b.cells[colIndex] ? b.cells[colIndex].textContent : "";
    const aVal = cleanVal(aText, type);
    const bVal = cleanVal(bText, type);

    if (aVal < bVal) return currentDir === "asc" ? -1 : 1;
    if (aVal > bVal) return currentDir === "asc" ? 1 : -1;
    return 0;
  });

  rows.forEach(r => tbody.appendChild(r));
}

function filterActiveTable() {
  const q = document.getElementById("searchInput").value.toLowerCase();
  const activeTab = document.querySelector(".tab-content.active");
  if (!activeTab) return;
  const rows = activeTab.querySelectorAll("tbody tr");
  rows.forEach(r => {
    const text = r.textContent.toLowerCase();
    r.style.display = text.includes(q) ? "" : "none";
  });
}
</script>""")

html_lines.append("</body>")
html_lines.append("</html>")

with open("benchmark_table.html", "w", encoding="utf-8") as f:
    f.write("\n".join(html_lines))

print("Done! Cleaned emoticons and removed (Top 50, Highlight 15) labels.")
