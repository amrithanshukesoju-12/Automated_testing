"""Generates JSON + HTML reports and an optional AI executive summary."""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Optional

from jinja2 import Environment

from .llm import LLMClient
from .models import Report, Status

_SUMMARY_SYSTEM = """You are a lead QA engineer writing a concise release-readiness summary for \
a newly deployed website feature. Given the structured test results, produce STRICT JSON:
{
  "risk_level": "low|medium|high|critical",
  "summary": "2-4 sentence executive summary of what was tested and the overall health",
  "top_findings": ["most important issue or confirmation", ...],
  "recommendation": "ship | ship with fixes | do not ship - with one-line reason"
}
Be specific and reference concrete failures. If everything passed, say so confidently."""


class Reporter:
    def __init__(self, llm: Optional[LLMClient] = None):
        self.llm = llm

    def enrich_with_ai(self, report: Report) -> None:
        if not self.llm or not self.llm.available:
            return
        payload = {
            "feature": report.config.get("feature"),
            "verdict": report.verdict(),
            "counts": report.counts(),
            "results": [
                {
                    "title": r.case.title,
                    "category": r.case.category.value,
                    "severity": r.case.severity.value,
                    "status": r.status.value,
                    "message": r.message,
                }
                for r in report.results
            ],
        }
        data = self.llm.complete_json(
            _SUMMARY_SYSTEM,
            "Test results:\n" + json.dumps(payload, ensure_ascii=False)[:12000],
            max_tokens=700,
        )
        if not data:
            return
        report.ai_risk_level = str(data.get("risk_level", ""))
        parts = []
        if data.get("summary"):
            parts.append(data["summary"])
        if data.get("top_findings"):
            parts.append("Top findings: " + "; ".join(str(f) for f in data["top_findings"]))
        if data.get("recommendation"):
            parts.append("Recommendation: " + str(data["recommendation"]))
        report.ai_summary = "\n\n".join(parts)

    def write(self, report: Report, output_dir: str) -> dict:
        os.makedirs(output_dir, exist_ok=True)
        json_path = os.path.join(output_dir, "report.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)

        html = self._render_html(report, output_dir)
        html_path = os.path.join(output_dir, "report.html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html)
        return {"json": json_path, "html": html_path}

    def _render_html(self, report: Report, output_dir: str) -> str:
        env = Environment(autoescape=True)
        env.filters["basename"] = lambda p: os.path.relpath(p, output_dir) if p else ""
        template = env.from_string(_HTML_TEMPLATE)
        stress = [r for r in report.results if r.case.category.value == "stress"]
        return template.render(
            report=report,
            results=report.results,
            counts=report.counts(),
            sev=report.severity_counts(),
            flaky=report.flaky_count(),
            verdict=report.verdict(),
            bugs_by_type=report.bugs_by_category(),
            stress=stress[0] if stress else None,
            suggestions=report.feature_suggestions,
            generated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            Status=Status,
        )


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>QA Report — {{ report.config.feature or report.config.url }}</title>
<style>
  :root{
    --bg:#0b1020; --card:#141b2e; --muted:#8a94a7; --text:#e7ecf5; --line:#232c44;
    --pass:#22c55e; --fail:#ef4444; --warn:#f59e0b; --skip:#64748b; --err:#b91c1c; --accent:#6366f1;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
  .wrap{max-width:1080px;margin:0 auto;padding:32px 20px 80px}
  h1{font-size:24px;margin:0 0 4px} h2{font-size:18px;margin:32px 0 12px}
  a{color:#93a4ff}
  .muted{color:var(--muted)}
  .verdict{display:inline-block;padding:6px 14px;border-radius:999px;font-weight:700;letter-spacing:.3px}
  .v-PASS{background:rgba(34,197,94,.15);color:var(--pass);border:1px solid var(--pass)}
  .v-PASS.WITH{}
  .v-NEEDS{background:rgba(245,158,11,.15);color:var(--warn);border:1px solid var(--warn)}
  .v-BLOCK{background:rgba(239,68,68,.15);color:var(--fail);border:1px solid var(--fail)}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:12px;margin:20px 0}
  .stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
  .stat .n{font-size:26px;font-weight:700}
  .stat .l{font-size:12px;text-transform:uppercase;letter-spacing:.5px;color:var(--muted)}
  .n.pass{color:var(--pass)} .n.fail{color:var(--fail)} .n.warn{color:var(--warn)}
  .n.skip{color:var(--skip)} .n.err{color:var(--err)}
  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:12px}
  .ai{border-left:3px solid var(--accent);white-space:pre-wrap}
  .result{border:1px solid var(--line);border-radius:12px;margin-bottom:10px;overflow:hidden;background:var(--card)}
  .result summary{list-style:none;cursor:pointer;padding:14px 16px;display:flex;align-items:center;gap:12px}
  .result summary::-webkit-details-marker{display:none}
  .badge{font-size:11px;font-weight:700;padding:3px 9px;border-radius:6px;text-transform:uppercase}
  .b-passed{background:rgba(34,197,94,.15);color:var(--pass)}
  .b-failed{background:rgba(239,68,68,.15);color:var(--fail)}
  .b-warning{background:rgba(245,158,11,.15);color:var(--warn)}
  .b-skipped{background:rgba(100,116,139,.15);color:var(--skip)}
  .b-error{background:rgba(185,28,28,.2);color:#fca5a5}
  .title{flex:1;font-weight:600}
  .cat{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px}
  .sev{font-size:11px;padding:2px 8px;border-radius:6px;border:1px solid var(--line);color:var(--muted)}
  .sev-critical{color:#fca5a5;border-color:#7f1d1d} .sev-high{color:#fdba74;border-color:#7c2d12}
  .body{padding:0 16px 16px;border-top:1px solid var(--line)}
  .body p{margin:12px 0 6px}
  pre{background:#0a0f1e;border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto;font-size:12.5px}
  ul.steps{margin:6px 0;padding-left:20px;color:var(--muted)}
  .shots{display:flex;gap:10px;flex-wrap:wrap;margin-top:10px}
  .shots img{max-width:320px;border:1px solid var(--line);border-radius:8px}
  .tag{display:inline-block;font-size:11px;background:rgba(99,102,241,.15);color:#c7d2fe;padding:2px 8px;border-radius:6px;margin-left:6px}
  .tag.flaky{background:rgba(245,158,11,.18);color:#fcd34d}
  .n.flaky{color:var(--warn)}
  table.data{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}
  table.data th,table.data td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);font-size:13.5px;vertical-align:top}
  table.data th{color:var(--muted);text-transform:uppercase;font-size:11px;letter-spacing:.5px}
  table.data tr:last-child td{border-bottom:none}
  .pill{display:inline-block;font-size:11px;padding:2px 8px;border-radius:999px;border:1px solid var(--line)}
  .imp-high{color:#86efac;border-color:#166534} .imp-medium{color:#fcd34d;border-color:#854d0e} .imp-low{color:#93a4ff;border-color:#3730a3}
  .metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(90px,1fr));gap:10px;margin-top:10px}
  .metric{background:#0a0f1e;border:1px solid var(--line);border-radius:10px;padding:10px}
  .metric .mv{font-size:18px;font-weight:700} .metric .ml{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px}
  footer{margin-top:40px;color:var(--muted);font-size:12px;text-align:center}
</style>
</head>
<body>
<div class="wrap">
  <h1>Automated QA Report</h1>
  <div class="muted">{{ report.config.url }}</div>
  {% if report.config.feature %}<div style="margin-top:6px"><strong>Feature:</strong> {{ report.config.feature }}</div>{% endif %}
  <div style="margin:16px 0">
    {% set v = verdict %}
    <span class="verdict {% if v=='PASS' %}v-PASS{% elif v=='BLOCK' %}v-BLOCK{% else %}v-NEEDS{% endif %}">{{ v }}</span>
    {% if report.ai_risk_level %}<span class="tag">AI risk: {{ report.ai_risk_level }}</span>{% endif %}
    <span class="muted" style="margin-left:10px">{{ '%.1f'|format(report.duration_s) }}s · {{ report.pages|length }} page(s) · {{ results|length }} checks</span>
  </div>

  <div class="grid">
    <div class="stat"><div class="n pass">{{ counts.passed }}</div><div class="l">Passed</div></div>
    <div class="stat"><div class="n fail">{{ counts.failed }}</div><div class="l">Failed</div></div>
    <div class="stat"><div class="n warn">{{ counts.warning }}</div><div class="l">Warnings</div></div>
    <div class="stat"><div class="n err">{{ counts.error }}</div><div class="l">Errors</div></div>
    <div class="stat"><div class="n skip">{{ counts.skipped }}</div><div class="l">Skipped</div></div>
    {% if flaky %}<div class="stat"><div class="n flaky">{{ flaky }}</div><div class="l">Flaky</div></div>{% endif %}
  </div>

  {% if report.ai_summary %}
  <h2>Executive Summary</h2>
  <div class="card ai">{{ report.ai_summary }}</div>
  {% endif %}

  <h2>1) Bugs Found — by type</h2>
  {% set bug_types = bugs_by_type.keys() | reject('equalto', 'stress') | list %}
  {% if bug_types %}
  <table class="data">
    <tr><th>Type</th><th>Count</th><th>Findings</th></tr>
    {% for cat in bug_types %}
    <tr>
      <td><span class="cat">{{ cat }}</span></td>
      <td>{{ bugs_by_type[cat] | length }}</td>
      <td>
        {% for r in bugs_by_type[cat] %}
          <div><span class="badge b-{{ r.status.value }}">{{ r.status.value }}</span>
          <span class="sev sev-{{ r.case.severity.value }}">{{ r.case.severity.value }}</span>
          {{ r.message }}</div>
        {% endfor %}
      </td>
    </tr>
    {% endfor %}
  </table>
  {% else %}
  <div class="card"><span style="color:var(--pass)">No bugs found across any category.</span></div>
  {% endif %}

  {% if stress %}
  <h2>3) Stress Testing</h2>
  <div class="card">
    <p><span class="badge b-{{ stress.status.value }}">{{ stress.status.value }}</span>
       <strong>{{ stress.message }}</strong></p>
    {% set m = stress.details.metrics %}
    {% if m %}
    <div class="metrics">
      <div class="metric"><div class="mv">{{ m.requests }}</div><div class="ml">Requests</div></div>
      <div class="metric"><div class="mv">{{ m.concurrency }}</div><div class="ml">Concurrency</div></div>
      <div class="metric"><div class="mv">{{ m.ok }}</div><div class="ml">OK</div></div>
      <div class="metric"><div class="mv">{{ m.failed }}</div><div class="ml">Failed</div></div>
      <div class="metric"><div class="mv">{{ (m.error_rate * 100) | round(1) }}%</div><div class="ml">Error rate</div></div>
      <div class="metric"><div class="mv">{{ m.latency_ms.p50 }}</div><div class="ml">p50 ms</div></div>
      <div class="metric"><div class="mv">{{ m.latency_ms.p95 }}</div><div class="ml">p95 ms</div></div>
      <div class="metric"><div class="mv">{{ m.latency_ms.max }}</div><div class="ml">max ms</div></div>
      <div class="metric"><div class="mv">{{ m.throughput_rps }}</div><div class="ml">req/s</div></div>
    </div>
    {% endif %}
  </div>
  {% endif %}

  {% if suggestions %}
  <h2>4) Suggested New Features</h2>
  <table class="data">
    <tr><th>Feature</th><th>Impact</th><th>Effort</th><th>Why it helps</th></tr>
    {% for s in suggestions %}
    <tr>
      <td><strong>{{ s.title }}</strong>{% if s.source == 'ai' %} <span class="tag">AI</span>{% endif %}</td>
      <td><span class="pill imp-{{ s.impact }}">{{ s.impact }}</span></td>
      <td><span class="pill imp-{{ s.effort }}">{{ s.effort }}</span></td>
      <td>{{ s.rationale }}</td>
    </tr>
    {% endfor %}
  </table>
  {% endif %}

  <h2>2) Feature Testing — all checks</h2>
  {% for r in results %}
  <details class="result" {% if r.status.value in ['failed','error'] %}open{% endif %}>
    <summary>
      <span class="badge b-{{ r.status.value }}">{{ r.status.value }}</span>
      <span class="title">{{ r.case.title }}</span>
      <span class="sev sev-{{ r.case.severity.value }}">{{ r.case.severity.value }}</span>
      <span class="cat">{{ r.case.category.value }}</span>
      {% if r.case.source == 'ai' %}<span class="tag">AI</span>{% endif %}
      {% if r.flaky %}<span class="tag flaky">FLAKY</span>{% endif %}
    </summary>
    <div class="body">
      <p><strong>{{ r.message }}</strong> <span class="muted">({{ '%.0f'|format(r.duration_ms) }} ms)</span></p>
      {% if r.case.description %}<div class="muted">{{ r.case.description }}</div>{% endif %}
      {% if r.case.steps %}
      <ul class="steps">{% for s in r.case.steps %}<li>{{ s }}</li>{% endfor %}</ul>
      {% endif %}
      {% if r.details %}<pre>{{ r.details | tojson(indent=2) }}</pre>{% endif %}
      {% if r.evidence %}
      <div class="shots">
        {% for e in r.evidence %}<a href="{{ e | basename }}" target="_blank"><img src="{{ e | basename }}"/></a>{% endfor %}
      </div>
      {% endif %}
    </div>
  </details>
  {% endfor %}

  <footer>Generated {{ generated }} · Automated Testing Agent</footer>
</div>
</body>
</html>
"""
