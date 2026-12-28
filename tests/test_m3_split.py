# -*- coding: utf-8 -*-
"""M-3 structural ratchet (audit 09 item 7): giant functions may only shrink.

WHITELIST = module-level functions still >=300 lines. Entries may only be
REMOVED, never added; re-freezing an already-listed entry upward needs an
explicit S-number note (RA-25 errata, S66: the old "never add" wording went
stale when S65-P3 legitimately re-froze two entries on 2026-10-21).
tools_change_messages split (2026-10-20) moved 768 -> 205 lines into 11
module-level helpers, all verified here.
"""
import ast
import pathlib

_ROOT = pathlib.Path(__file__).resolve().parents[1]

# whitelist retired 2026-10-20: server.py has no module-level function >=300
GIANT_WHITELIST = {
    # S65-P3：lifespan +19 行（引擎启动/停止钩子）、ws +5 行（save_settings 热更）越过 300 线，冻结现值，后续拆分时下调
    # S146（M5）：lifespan +2 行（外联 API 免 token 开关同步钩子），冻结现值
    # S336：client 创建区装闸（wrap_client/max_retries 注记）+3 越线，重冻结现值
    "lifespan": 324,  # S387: global client 改 ProxiedAsyncClient 按目标选路（322→324）
    # S71：ws +4 行（get_diary_im_targets 两行分支，重活已抽 _ws_diary_im_targets 模块级 helper），重冻结 302->306
    "websocket_endpoint": 306,
    # S132/S150/S153/S330：execute_approved_tool 曾因 import+副本表 314→325 冻结；
    # S356b 删本地 _TOOL_HOOKS 副本直连主表，巨体消失，白名单条目移除
    # S296（RA-25 勘误惯例）：绕圈熔断接线 +3（observe 调用/注入循环）越线，
    # helper 化（_spiral_observe/_spiral_observe_ns）后重冻结现值，后续只准缩
    "_stream_tool_round": 303,
    # S336/S352/S354：stream_generator 曾 315 冻结；S356b3 装配/帧构造抽
    # py/stream_gen_helpers.py + 死码清除 → 261 行，白名单条目移除
}

STREAM_HELPERS = [
    "_stream_desktop_capture",
    "_stream_context_compress",
    "_stream_character_context",
    "_stream_async_tools",
    "_stream_kb_before",
    "_stream_web_search_pre",
    "_stream_filter_tools",
    "_stream_deepsearch_pre",
    "_stream_reasoner_prep",
    "_stream_first_pass",
    "_stream_drs_round",
    "_stream_tool_round",
    "_stream_reasoner_update",
    "_stream_regrab",
    "_stream_loop_pass",
    "_stream_second_round",  # S163：工具循环轮（自纠重试）自 stream_generator 拆出
    "_stream_drs_loop_round",
    "_stream_round_compress",
    "_stream_usage_event",
    "_stream_finalize_jobs",
    "stream_generator",
]

COMPLETE_HELPERS = [
    "_apply_context_compression",
    "_complete_character_context",
    "_complete_web_search_setup",
    "_complete_reasoner_prep",
    "_complete_drs_step",
    "_ns_tool_round",
    "_ns_reasoner_pass",
    "_complete_finalize",
]

DISPATCH_HELPERS = [
    "_build_tool_hooks",
    "_plan_mode_block",
    "_sensitive_approval",
]

TCM_HELPERS = [
    "_inject_workspace_memory",
    "_append_permission_mode_message",
    "_append_todos_context",
    "_append_agents_md",
    "_append_project_skills",
    "_resolve_agent_name",
    "_append_tts_voice_prompts",
    "_append_avatar_prompts",
    "_append_affection_prompt",
    "_append_a2ui_prompt",
    "_inject_task_checkpoint",
]


def _module_funcs():
    tree = ast.parse((_ROOT / "server.py").read_text(encoding="utf-8-sig"))
    return [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _pb_funcs():
    # S300：提示词装配域迁至 py/prompt_builders.py，棘轮随迁（存在性+<300 语义不变）
    tree = ast.parse((_ROOT / "py" / "prompt_builders.py").read_text(encoding="utf-8-sig"))
    return [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


# S304（RA-25 勘误惯例）：S300-S304 域拆分后，函数行数为唯一事实源——
# 棘轮扫描面并入迁出模块（server re-export 仅 import 行）；新增上限见
# test_composition_root_line_budgets（composition root 总量锁 + 引擎单文件封顶）。

# S304：composition root 终态锁——server.py 为端点/lifespan/全局状态装配层，
# 只准缩不许涨（re-export import 行浮动在预算内）；引擎文件同法冻结现值。
FILE_LINE_BUDGETS = {
        "server.py": 3246,  # S394c: remove_kb path_under 围栏（3206→3209）；S419c: env-info 执行具名按权限模式门控（local+ds，+7）；S422a: auth_guard 路由感知收口点号豁免 +_matches_api_route（3216→3236）；S422d: _assemble_toolkit 注入 builtin_reserved_names 保留名（3236→3242）；S423: _matches_api_route 计 PARTIAL 堵动词探测存在性预言机（3242→3246）
    # S354: +_round_fr 捕获×2/usage 分桶回灌（1764→1769）
    "py/stream_engine.py": 1821,   # S390: 桌面截图入注入管道（1797→1799）；S419b: 图像魔数注记按声明集门控 CDP 具名（1799→1803）；S422c: 审批预检外移 _approval_precheck_live 解析活动标签实时 URL（1803→1818，巨函数 _stream_tool_round 行中性不动）；S436: _MemDbg 检索/写观测插桩（1818→1821）
    # S353: +merge/防连压守卫；S354: +length 熔断原语/notes/guardrail 分桶传参（1523→1549）
    "py/stream_prep.py": 1616,  # S385: 召回剥噪+移尾（1554→1557）；S398: _stream_web_search_pre 恒追加 browser_lookup（1557→1570）；S436: _MemDbg 检索观测插桩（1570→1583）；S445: L1 目标水位深剪+streak 强制 L2 升级（1583→1616）
    "py/complete_engine.py": 1113,  # S398: 单点绑定 helper + web 搜索恒追加 browser_lookup（1010→1030）；S399: 非流式 drain helper（1030→1040）；S403: 循环内空响应/泄漏加固 helper（1040→1070）；S405: cowork 两引擎对齐 helper _ns_cowork_align（1070→1095）；S436: _MemDbg 检索/写观测插桩（1095→1113）
    "py/prompt_builders.py": 1132,  # S393: S319 规矩加⑤抽象优先限定（1122→1124）；S419c: get_system_context 执行具名参数门控（1124→1132）
    # S352: +轮内管线/事件帧；S354: +length 熔断消费×2（650→658）
    "py/stream_response.py": 645,  # S383: +inflight 无痕豁免条件 1 行（610→611）；S398: web 搜索预处理后防御性重绑（611→620）；S403: 循环内空响应/正文泄漏加固（620→645）
    "py/vision_tools.py": 618,  # S392: 二手上限单键装配 +8（601→609）；S419b: blob/防盗链提示按声明集门控 CDP 具名（609→618）
    # S330：one-shot grant 规则 C3 +6
    "py/tool_hooks.py": 896,  # S337: +bg 三工具钩子表项；S345: +执行层白名单硬校验；S349: +workspace-yolo 规则A注释；S350: +grant 收回 wrapper；S355: +规则D2 shell 前缀放行；S361a: +规则C4 时效能力授权；S393: +治理闸 _s393_approval 双路径接线（650→681）；S394b: +动态工具/party 审批 _s394_approval+SUB_AGENT_CTX（681→765）；S395: +默认送审兜底接线+precheck 补 plan 硬拦同闸（765→790）；S396: +dyn 工具 grant 感知+default_gate 传参（790→800）；S404: 声明集判定统一（可见性=可达性，800→840）；S412: +外部通道族统一送审 _external_channel_approval 双路径接线（840→868）；S413: +单一来源路由 catalog 显式判 external/task+补 multi_tool_use 前缀剥离（868→878）；S422c: page_url 透传 authorize/_s393_approval + dispatch 前解析活动标签实时 URL（878→892）；S422d: dispatch 内置 hook 分支加 spec.source==builtin 兜底来源倒挂（892→896）
    # S332：让位 L1/L2 三级化+动态尾窗（对齐 opencode 完整压缩闭环）
    "py/group_memory.py": 461,
    # S329：record_always_allow 全局层路由 +2
    # S330：主注册表 fallback +9
    # S355: +shell always 前缀落库路由（361→373）
    "py/approval_exec.py": 373,
}


def test_composition_root_line_budgets():
    for rel, cap in FILE_LINE_BUDGETS.items():
        n = len((_ROOT / rel).read_text(encoding="utf-8-sig").splitlines())
        assert n <= cap, "%s grew: %d -> %d lines (cap %d) -- 引擎域只准缩" % (rel, cap, n, cap)


def test_giant_function_whitelist_only_shrinks():
    found = {}
    nodes = list(_module_funcs())
    # S304：execute_approved_tool/stream_generator 等 >=300 行巨体随域拆分迁出，
    # 冻结值随迁扫描（体逐字未动；只准缩语义不变）
    for rel in ("py/stream_response.py", "py/approval_exec.py"):
        tree = ast.parse((_ROOT / rel).read_text(encoding="utf-8-sig"))
        nodes += [n for n in tree.body
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for n in nodes:
        size = n.end_lineno - n.lineno + 1
        if size >= 300:
            found[n.name] = size
    assert set(found) <= set(GIANT_WHITELIST), (
        "new >=300-line function(s): %s -- split instead of adding to the "
        "whitelist" % (set(found) - set(GIANT_WHITELIST))
    )
    for name, frozen in GIANT_WHITELIST.items():
        if name in found:
            assert found[name] <= frozen, (
                "%s grew: %d -> %d lines" % (name, frozen, found[name])
            )


def test_tcm_split_helpers_present_and_small():
    funcs = {n.name: n for n in _module_funcs()}
    tcm = funcs["tools_change_messages"]
    assert tcm.end_lineno - tcm.lineno + 1 < 300
    # S300：装配器本体迁 py/prompt_builders.py（server 侧仅存调用），存在性/尺寸钉改指新源
    pb = {n.name: n for n in _pb_funcs()}
    for h in TCM_HELPERS:
        assert h in pb, "helper %s missing" % h
        assert pb[h].end_lineno - pb[h].lineno + 1 < 300


def _tk_funcs():
    # S301：dispatch/钩子/审批预检域迁 py/tool_hooks.py，棘轮随迁（存在性+<300 语义不变）
    tree = ast.parse((_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8-sig"))
    return [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def test_dispatch_split_helpers_and_hooks_literal():
    tk = {n.name: n for n in _tk_funcs()}
    assert tk["dispatch_tool"].end_lineno - tk["dispatch_tool"].lineno + 1 < 300
    for h in DISPATCH_HELPERS:
        assert h in tk, "helper %s missing" % h
        assert tk[h].end_lineno - tk[h].lineno + 1 < 300
    # py/audit_tools.py parses this literal to audit hook-table consistency
    # S301：钩子表构建函数已迁出，字面量钉改扫 py/tool_hooks.py（执行侧拷贝仍在 server，S304 随迁）
    src = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8-sig")
    assert "_TOOL_HOOKS = {" in src or "_srv()._TOOL_HOOKS = {" in src


def test_tool_dispatch_module_helpers_present_and_small():
    # 批 2h3：审批哨兵与 dispatch helpers 迁入 py/tool_dispatch.py
    tree = ast.parse((_ROOT / "py" / "tool_dispatch.py").read_text(encoding="utf-8-sig"))
    funcs = {n.name: n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for h in ("_approval_payload", "_is_approval_result", "dispatch_external_tool",
              "dispatch_task_center_tool", "dispatch_unknown_tool"):
        assert h in funcs, "helper %s missing" % h
        assert funcs[h].end_lineno - funcs[h].lineno + 1 < 300
    src = (_ROOT / "py" / "tool_dispatch.py").read_text(encoding="utf-8-sig")
    assert "_APPROVAL_PREFIX = " in src


def test_complete_split_helpers_present_and_small():
    funcs = {n.name: n for n in _module_funcs()}
    # S303：complete 引擎域迁 py/complete_engine.py，存在性/尺寸钉合并扫描（体逐字未动）
    for path in (_ROOT / "py" / "complete_engine.py",):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.setdefault(n.name, n)
    assert funcs["_generate_complete_impl"].end_lineno - funcs["_generate_complete_impl"].lineno + 1 < 300
    for h in COMPLETE_HELPERS:
        assert h in funcs, "helper %s missing" % h
        assert funcs[h].end_lineno - funcs[h].lineno + 1 < 300


def test_stream_split_helpers_present_and_small():
    # M-3 batch 4: stream engine fully split -- shell, the (now module-level)
    # stream_generator and every delegated block stay under 300 lines.
    # S302a/S304：helper 域与响应装配层已迁出，存在性/尺寸钉合并扫描（体逐字未动）
    funcs = {n.name: n for n in _module_funcs()}
    for path in (_ROOT / "py" / "stream_prep.py", _ROOT / "py" / "stream_engine.py",
                 _ROOT / "py" / "stream_response.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.setdefault(n.name, n)
    assert funcs["generate_stream_response"].end_lineno - funcs["generate_stream_response"].lineno + 1 < 300
    for h in STREAM_HELPERS:
        assert h in funcs, "helper %s missing" % h
        # S296：GIANT_WHITELIST 重冻结条目按冻结值封顶（只准缩，不允许新增）
        cap = GIANT_WHITELIST.get(h, 299)
        assert funcs[h].end_lineno - funcs[h].lineno + 1 <= cap
