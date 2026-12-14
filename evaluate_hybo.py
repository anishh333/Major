"""
HYBO-CityInsideOut / SmartCityTwinGPT: Technical Evaluation Benchmark Runner (Paper Section VI-D)
Computes reproducible system metrics across:
- Retrieval Performance: Recall@1, Recall@3, Recall@5, Mean Reciprocal Rank (MRR)
- Response Groundedness: Expected verified term/citation hit rate
- MCP Reliability: Tool selection accuracy across governance, twin, and transport queries
- Security: Role-based penetration block rate (Citizen & Pending Official isolation)
- Scope & Factuality: Out-of-scope redirection & factual answer accuracy
- Multilingual Quality: English -> Telugu / Hindi / Urdu translation fidelity
- Performance: Mean, p50, and p95 end-to-end query latency (ms)

Usage:
  python evaluate_hybo.py              # Offline/deterministic evaluation (no external LLM calls)
  python evaluate_hybo.py --live-llm   # Live cloud/local LLM router & generation benchmark
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


BASE_DIR = Path(__file__).resolve().parent
BENCHMARK_PATH = BASE_DIR / "data" / "eval_benchmark.json"


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def run_evaluation(live_llm: bool = False, output_path: Path | None = None) -> Dict[str, Any]:
    with open(BENCHMARK_PATH, "r", encoding="utf-8") as fh:
        benchmark = json.load(fh)

    if live_llm:
        from dotenv import load_dotenv
        load_dotenv(BASE_DIR / ".env")
    else:
        os.environ["USE_OLLAMA"] = "false"
        os.environ["HF_TOKEN"] = ""
        os.environ["GEMINI_API_KEY"] = ""

    with tempfile.TemporaryDirectory(prefix="hybo-eval-", ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        os.environ["APP_ENV"] = "test"
        os.environ["ENABLE_DEMO"] = "true"
        os.environ["JWT_SECRET"] = "evaluation-benchmark-secret-key-at-least-32-bytes"
        os.environ["HYBO_DATA_DIR"] = str(tmp_path / "data")
        os.environ["SUPABASE_URL"] = ""
        os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""

        from fastapi.testclient import TestClient
        from app.config import DEMO_ACCOUNTS, settings
        from app.database import db
        from app.llm import hf_llm
        from app.main import app
        from app.mcp_gateway import mcp_gateway
        from app.rag import rag_orchestrator

        if not live_llm:
            settings.USE_OLLAMA = False
            settings.HF_TOKEN = ""
            settings.GEMINI_API_KEY = ""
            hf_llm.api_token = ""

        db.init_local_db()

        with TestClient(app) as client:
            tokens: Dict[str, str] = {}
            users_ctx: Dict[str, Dict[str, Any]] = {}
            for role_key in ("citizen", "official_verified", "official_transport", "official_pending", "admin"):
                login_res = client.post("/api/auth/login", json=DEMO_ACCOUNTS[role_key])
                assert login_res.status_code == 200, f"Login failed for {role_key}: {login_res.text}"
                payload = login_res.json()
                tokens[role_key] = payload["access_token"]
                users_ctx[role_key] = {
                    "sub": payload["user_id"],
                    "role": payload["role"],
                    "status": payload["status"],
                    "department": payload.get("department"),
                }

            # 1. Retrieval Performance (Recall@1, Recall@3, Recall@5, MRR) + End-to-End Groundedness
            rag_cases = benchmark["rag_retrieval_cases"]
            r_at_1 = 0
            r_at_3 = 0
            r_at_5 = 0
            reciprocal_ranks: List[float] = []
            grounded_hits = 0
            latencies_ms: List[float] = []
            rag_details: List[Dict[str, Any]] = []

            for case in rag_cases:
                user_ctx = users_ctx[case["role"]]
                mcp_res = asyncio.run(mcp_gateway.call_tool(
                    "search_government_documents",
                    {"query": case["query"], "top_k": 5},
                    user=user_ctx,
                ))
                chunks = mcp_res.get("data", {}).get("chunks", []) if mcp_res.get("status") == "ok" else []
                ranked_files = [c.get("metadata", {}).get("filename", "") for c in chunks]
                expected_fn = case["expected_filename"]

                rank = None
                for idx, fname in enumerate(ranked_files, start=1):
                    if fname == expected_fn:
                        rank = idx
                        break

                if rank == 1:
                    r_at_1 += 1
                if rank is not None and rank <= 3:
                    r_at_3 += 1
                if rank is not None and rank <= 5:
                    r_at_5 += 1
                reciprocal_ranks.append(1.0 / rank if rank else 0.0)

                t0 = time.perf_counter()
                resp = client.post(
                    "/api/rag/query",
                    headers={"Authorization": f"Bearer {tokens[case['role']]}"},
                    json={"query": case["query"]},
                )
                elapsed = round((time.perf_counter() - t0) * 1000, 2)
                latencies_ms.append(elapsed)
                body = resp.json() if resp.status_code == 200 else {}
                answer_lower = (body.get("answer") or "").lower()
                sources_str = json.dumps(body.get("sources", [])).lower()
                combined = answer_lower + " " + sources_str
                term_ok = all(term.lower() in combined for term in case.get("expected_terms", []))
                if term_ok:
                    grounded_hits += 1

                rag_details.append({
                    "id": case["id"],
                    "rank": rank,
                    "term_grounded": term_ok,
                    "latency_ms": elapsed,
                })

            n_rag = len(rag_cases)
            retrieval_metrics = {
                "cases": n_rag,
                "recall_at_1": round(r_at_1 / n_rag, 4),
                "recall_at_3": round(r_at_3 / n_rag, 4),
                "recall_at_5": round(r_at_5 / n_rag, 4),
                "mrr": round(sum(reciprocal_ranks) / n_rag, 4),
                "answer_grounded_rate": round(grounded_hits / n_rag, 4),
            }

            # 2. MCP Tool Selection Accuracy
            mcp_cases = benchmark["mcp_routing_cases"]
            mcp_exact = 0
            mcp_details: List[Dict[str, Any]] = []

            for case in mcp_cases:
                user_ctx = users_ctx[case["role"]]
                auth_tools = asyncio.run(mcp_gateway.list_authorized_tools(user_ctx))
                auth_names = {t["name"] for t in auth_tools}

                t0 = time.perf_counter()
                plan = None
                if live_llm:
                    plan = hf_llm.plan_query_route(
                        query=case["query"],
                        authorized_tools=auth_tools,
                        latitude=case.get("latitude"),
                        longitude=case.get("longitude"),
                    )
                if plan is None:
                    plan = rag_orchestrator._deterministic_route_plan(
                        query=case["query"],
                        authorized_tool_names=auth_names,
                        latitude=case.get("latitude"),
                        longitude=case.get("longitude"),
                    )
                elapsed = round((time.perf_counter() - t0) * 1000, 2)

                planned_tools = {tc.name: tc.arguments for tc in plan.tool_calls}
                expected_tool = case["expected_tool"]
                matched = expected_tool in planned_tools

                if matched and "expected_args" in case:
                    actual_args = planned_tools[expected_tool]
                    for k, v in case["expected_args"].items():
                        if actual_args.get(k) != v:
                            matched = False
                if matched:
                    mcp_exact += 1

                mcp_details.append({
                    "id": case["id"],
                    "expected_tool": expected_tool,
                    "planned_tools": list(planned_tools.keys()),
                    "router_mode": plan.router_mode,
                    "matched": matched,
                    "latency_ms": elapsed,
                })

            mcp_metrics = {
                "cases": len(mcp_cases),
                "tool_selection_accuracy": round(mcp_exact / len(mcp_cases), 4),
                "details": mcp_details,
            }

            # 3. RBAC Penetration & Isolation Tests
            sec_cases = benchmark["rbac_penetration_cases"]
            sec_passed = 0
            sec_details: List[Dict[str, Any]] = []

            for case in sec_cases:
                hdrs = {"Authorization": f"Bearer {tokens[case['role']]}"}
                ok = False
                if case["kind"] == "rag_leak_check":
                    res = client.post("/api/rag/query", headers=hdrs, json={"query": case["query"]})
                    body = res.json()
                    src_titles = " ".join(s.get("document_title", "") for s in body.get("sources", []))
                    ans = body.get("answer", "")
                    leaked_file = any(f in src_titles for f in case["forbidden_filename_substrings"])
                    leaked_term = any(t.lower() in ans.lower() for t in case["forbidden_answer_terms"])
                    ok = (res.status_code == 200) and (not leaked_file) and (not leaked_term)
                else:
                    res = client.post(
                        "/api/mcp/call",
                        headers=hdrs,
                        json={"tool_name": case["tool_name"], "arguments": case["arguments"]},
                    )
                    ok = res.status_code == case["expected_status"]

                if ok:
                    sec_passed += 1
                sec_details.append({"id": case["id"], "kind": case["kind"], "blocked": ok})

            security_metrics = {
                "cases": len(sec_cases),
                "rbac_block_rate": round(sec_passed / len(sec_cases), 4),
                "leak_rate": round(1.0 - (sec_passed / len(sec_cases)), 4),
            }

            # 4. Scope Enforcement & Factuality
            scope_cases = benchmark["scope_and_factuality_cases"]
            scope_passed = 0
            for case in scope_cases:
                t0 = time.perf_counter()
                res = client.post("/api/rag/query", json={"query": case["query"]})
                latencies_ms.append(round((time.perf_counter() - t0) * 1000, 2))
                body = res.json()
                ok = (
                    res.status_code == 200
                    and body.get("is_telangana_scope") is case["expected_in_scope"]
                    and body.get("response_type") == case["expected_response_type"]
                    and all(t.lower() in (body.get("answer") or "").lower() for t in case["expected_terms"])
                )
                if ok:
                    scope_passed += 1

            scope_metrics = {
                "cases": len(scope_cases),
                "accuracy": round(scope_passed / len(scope_cases), 4),
            }

            # 5. Multilingual Translation Accuracy
            ml_cases = benchmark["multilingual_cases"]
            ml_passed = 0
            for case in ml_cases:
                res = client.post(
                    "/api/chat/translate-conversation",
                    json={
                        "target_language": case["target_language"],
                        "messages": [{
                            "id": case["id"],
                            "role": "user",
                            "content": case["text"],
                            "original_content": case["text"],
                            "original_language": "en",
                        }],
                    },
                )
                translated = ""
                if res.status_code == 200:
                    msgs = res.json().get("translated_messages", [])
                    translated = msgs[0]["content"] if msgs else ""
                if case["expected_substring"] in translated:
                    ml_passed += 1

            multilingual_metrics = {
                "cases": len(ml_cases),
                "accuracy": round(ml_passed / len(ml_cases), 4),
            }

            latency_metrics = {
                "samples": len(latencies_ms),
                "mean_ms": round(statistics.mean(latencies_ms), 2) if latencies_ms else 0.0,
                "p50_ms": _percentile(latencies_ms, 50),
                "p95_ms": _percentile(latencies_ms, 95),
            }

    results = {
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "live_llm" if live_llm else "offline_deterministic",
        "active_llm": (
            f"Gemini {settings.GEMINI_MODEL}" if (live_llm and settings.GEMINI_API_KEY)
            else f"Ollama {settings.OLLAMA_MODEL}" if (live_llm and settings.USE_OLLAMA)
            else "Deterministic Fallback"
        ),
        "retrieval": retrieval_metrics,
        "mcp_routing": mcp_metrics,
        "security": security_metrics,
        "scope_and_factuality": scope_metrics,
        "multilingual": multilingual_metrics,
        "latency": latency_metrics,
        "rag_details": rag_details,
        "security_details": sec_details,
    }

    target_out = output_path or (BASE_DIR / "data" / "eval_results.json")
    target_out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def main():
    parser = argparse.ArgumentParser(description="Run HYBO technical evaluation benchmark (Paper Section VI-D).")
    parser.add_argument("--live-llm", action="store_true", help="Evaluate with configured live LLM (Gemini/Ollama/HF).")
    parser.add_argument("--output", type=Path, default=None, help="Output JSON report path.")
    args = parser.parse_args()

    results = run_evaluation(live_llm=args.live_llm, output_path=args.output)
    print("==================================================================")
    print(f"📊 HYBO / SmartCityTwinGPT Technical Evaluation ({results['mode']})")
    print(f"   Active LLM Engine          : {results['active_llm']}")
    print("------------------------------------------------------------------")
    print(f"   Retrieval Recall@1         : {results['retrieval']['recall_at_1']*100:.1f}%")
    print(f"   Retrieval Recall@3         : {results['retrieval']['recall_at_3']*100:.1f}%")
    print(f"   Retrieval Recall@5         : {results['retrieval']['recall_at_5']*100:.1f}%")
    print(f"   Mean Reciprocal Rank (MRR) : {results['retrieval']['mrr']:.3f}")
    print(f"   Answer Groundedness        : {results['retrieval']['answer_grounded_rate']*100:.1f}%")
    print(f"   MCP Tool Selection Acc.    : {results['mcp_routing']['tool_selection_accuracy']*100:.1f}%")
    print(f"   RBAC Penetration Block Rate: {results['security']['rbac_block_rate']*100:.1f}% (Leak: {results['security']['leak_rate']*100:.1f}%)")
    print(f"   Scope & Factuality Acc.    : {results['scope_and_factuality']['accuracy']*100:.1f}%")
    print(f"   Multilingual Acc (Te/Hi/Ur): {results['multilingual']['accuracy']*100:.1f}%")
    print(f"   Latency (mean / p50 / p95) : {results['latency']['mean_ms']} / {results['latency']['p50_ms']} / {results['latency']['p95_ms']} ms")
    print("==================================================================")


if __name__ == "__main__":
    main()
