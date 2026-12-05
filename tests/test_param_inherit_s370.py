# -*- coding: utf-8 -*-
"""S370 pins：paramInherited 判据=键不存在（reasoning_effort 死勾选框复活）。

行为验证走 node 真跑（从 22_providers.js 提取三方法体到 stub vm），
非纯源钉——覆盖「defaults 全 9 键取消勾选后必非继承」回归。
"""
import json
import os
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PROVIDERS_JS = _ROOT / "static" / "js" / "methods" / "22_providers.js"

_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.env.SAP_PROVIDERS_JS, 'utf8');
const i = src.indexOf('cardParams(provider) {');
const j = src.indexOf('// ===== S364');
if (i < 0 || j < 0 || j <= i) { console.error('extract fail'); process.exit(2); }
const body = src.slice(i, j);
const vm = eval('({' + body + ' autoSaveSettings(){}, t(k){return k;} })');
const KEYS = ["temperature","top_p","presence_penalty","top_k","min_p",
              "repetition_penalty","max_tokens","reasoning_effort","contextWindow"];
const fails = [];
const p = {};
for (const k of KEYS) if (vm.paramInherited(p, k) !== true) fails.push("fresh-not-inherit:" + k);
for (const k of KEYS) {
  vm.setParamInherit(p, k, false);
  if (vm.paramInherited(p, k) !== false) fails.push("dead-row:" + k);
}
for (const k of KEYS) {
  vm.setParamInherit(p, k, true);
  if (vm.paramInherited(p, k) !== true) fails.push("recheck-not-inherit:" + k);
}
const q = { params: { reasoning_effort: null } };   // 取消勾选/清空下拉后的形态
if (vm.paramInherited(q, 'reasoning_effort') !== false) fails.push("null-override");
if (vm.paramInherited(q, 'temperature') !== true) fails.push("null-mixed");
const r = { params: { temperature: 0.7 } };          // 数字覆盖=非继承
if (vm.paramInherited(r, 'temperature') !== false) fails.push("number-override");
if (vm.paramInherited(r, 'top_p') !== true) fails.push("number-mixed");
console.log(JSON.stringify(fails));
process.exit(fails.length ? 1 : 0);
"""


def _run_node(tmp_path):
    h = tmp_path / "harness.js"
    h.write_text(_HARNESS, encoding="utf-8")
    return subprocess.run(
        ["node", str(h)], capture_output=True, text=True, cwd=str(_ROOT),
        env={**os.environ, "SAP_PROVIDERS_JS": str(_PROVIDERS_JS)})


class TestParamInheritBehavior:
    def test_all_keys_toggle_survive(self, tmp_path):
        r = _run_node(tmp_path)
        assert r.returncode == 0, (r.stdout, r.stderr)
        fails = json.loads(r.stdout.strip().splitlines()[-1])
        assert fails == [], fails


class TestSourcePins:
    def test_new_criterion(self):
        s = _PROVIDERS_JS.read_text(encoding="utf-8")
        assert "return !(key in this.cardParams(provider));" in s
        assert "v === undefined || v === null || v === ''" not in s

    def test_s364_null_semantics_kept(self):
        s = _PROVIDERS_JS.read_text(encoding="utf-8")
        assert "reasoning_effort: null" in s  # defaults 表不动（S364 语义保留）

    def test_template_bindings_untouched(self):
        page = (_ROOT / "static" / "templates" / "page_model-config.html").read_text(encoding="utf-8")
        assert "paramInherited(provider, row.key)" in page
        assert "setParamInherit(provider, 'reasoning_effort', v)" in page
        assert "paramInherited(provider, 'reasoning_effort')" in page
