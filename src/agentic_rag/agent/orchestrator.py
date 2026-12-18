"""Điều phối một lượt hỏi: guardrail -> router -> (direct | rag | agent | plan | clarify) -> kiểm tra trích dẫn + critic -> trả lời."""
from __future__ import annotations

import copy
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterator

from ..llm.base import LLMClient, LLMError, Message
from ..cache import make_cache
from ..online_eval import schedule as schedule_online_eval
from .summarizer import maybe_summarize
from ..llm.traced import TracedLLM
from ..auth import Principal
from ..observability import Tracer
from ..retrieval.pipeline import RAGPipeline
from ..tools.base import ToolContext, ToolRegistry
from . import prompts
from .critic import Critic
from .evidence import EvidenceStore
from .guardrails import Budget, sanitize_user_input
from .memory import Session
from .planner import PlanExecutor, Planner, synthesize, synthesize_stream
from .react import AgentSpec, ReActAgent
from .router import Router

log = logging.getLogger(__name__)
CAVEAT = "\n\n_Lưu ý: một số ý trong câu trả lời có thể chưa được tài liệu xác nhận đầy đủ. Vui lòng kiểm tra lại với phòng Đào tạo._"


@dataclass
class StreamEvent:
    event: str  # "status" | "token" | "done" | "error"
    data: dict[str, Any]

    def to_sse(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False)
        return f"event: {self.event}\ndata: {payload}\n\n"


@dataclass
class Answer:
    text: str
    route: str
    sources: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    trace_id: str = ""
    usage: dict = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"answer": self.text, "route": self.route, "sources": self.sources, "warnings": self.warnings,
                "trace_id": self.trace_id, "usage": self.usage}


class AgenticRAG:
    def __init__(self, settings, llm: LLMClient, pipeline: RAGPipeline, registry: ToolRegistry):
        self.s, self.llm, self.pipeline, self.registry = settings, llm, pipeline, registry
        self.cache = make_cache(settings, pipeline)  # None nếu CACHE_MODE=off (mặc định)

    def _usage(self, budget, tracer) -> dict:
        """Số liệu dùng cho một request. Ưu tiên số của Tracer (tính MỌI lời gọi LLM kể cả stream); thiếu thì dùng Budget."""
        u = budget.usage
        t = tracer.usage_summary()
        use_t = t["llm_calls"] > 0
        return {"llm_calls": t["llm_calls"] if use_t else budget.llm_calls, "tool_calls": budget.tool_calls,
                "input_tokens": t["input_tokens"] if use_t else u.input_tokens,
                "output_tokens": t["output_tokens"] if use_t else u.output_tokens,
                "cost_usd": t["cost_usd"], "usage_estimated": t["usage_estimated"]}

    def _bind(self, tracer: Tracer, budget: Budget | None = None) -> "AgenticRAG":
        """Bản sao dùng riêng cho một request: llm được bọc để mỗi lần gọi LLM thành một span `llm_call` của trace này."""
        bound = copy.copy(self)
        bound._base_llm = self.llm      # client gốc (không gắn trace) cho việc chấm điểm nền
        bound.llm = TracedLLM(self.llm, tracer, budget)
        return bound

    # ------------------------------------------------------------------ API chính
    def ask(self, question: str, session: Session | None = None, *, user_id: str | None = None,
            confirm=None, verbose: bool = False, principal: Principal | None = None) -> Answer:
        s = self.s
        if principal is not None:
            if user_id is not None and user_id != principal.user_id:
                raise ValueError("user_id must match the authenticated Principal.")
            user_id = principal.user_id
        session = session or Session(user_id=user_id, max_turns=s.history_turns)
        user_id = user_id or session.user_id
        tracer = Tracer(verbose=verbose, sink_dir=s.trace_dir)
        budget = Budget.from_settings(s)
        self = self._bind(tracer, budget)  # từ đây self.llm là bản đã bọc; budget được charge ngay cả ở chat_stream
        tracer.set_io(input=question)
        tracer.set_identity(user_id=user_id, session_id=session.id)   # để Langfuse gom theo Users/Sessions
        evidence = EvidenceStore()
        today = date.fromisoformat(s.today) if s.today else date.today()
        ctx = ToolContext(evidence=evidence, settings=s, today=today, user_id=user_id,
                          confirm=confirm, principal=principal)
        ctx.extras["budget"] = budget  # để tool 'delegate' (multi-agent sau này) dùng chung ngân sách
        ctx.extras["tracer"] = tracer
        question = sanitize_user_input(question)
        warnings: list[str] = []
        route = "error"
        try:
            if not question:
                return Answer("Bạn muốn hỏi điều gì?", "clarify", trace_id=tracer.trace_id)
            history = session.history()
            hit = self.cache.lookup(question, history) if self.cache else None
            if hit:  # trả lời từ cache: không gọi LLM nào
                tracer.event("cache", hit=True, cache_kind=hit.kind, score=round(hit.score, 3), original_route=hit.route)
                session.add_turn(question, hit.text)
                tracer.set_io(output=hit.text)
                tracer.set_meta(route="cache", cache=hit.kind, **tracer.usage_summary())
                tracer.flush()
                return Answer(hit.text, "cache", hit.sources, ["cache_hit"], tracer.trace_id,
                              {"llm_calls": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}, tracer.events)
            decision = Router(self.llm, s, self.registry.describe(), tracer).route(question, history)
            route, q = decision.route, decision.standalone_question
            if route == "clarify":
                text = decision.clarifying_question or "Bạn có thể nói rõ hơn được không?"
            elif route == "direct":
                text = self._direct(question, history, ctx, budget)
            elif route == "rag":
                text = self._rag(q, ctx, tracer, budget)
            elif route == "plan":
                text = self._plan(q, ctx, tracer, budget)
            else:
                route = "agent"
                text = self._agent(q, history, ctx, tracer, budget)
            text, w = self._finalize(q, text, route, ctx, tracer, budget)
            warnings += w
            if self.cache:
                self.cache.store(question, history, text, route, evidence.sources_for(text), warnings, tracer.events)
        except LLMError as e:
            log.exception("LLM error")
            tracer.event("error", type="LLMError", message=str(e))
            text, warnings = "Xin lỗi, hệ thống AI đang gặp sự cố. Bạn vui lòng thử lại sau.", ["llm_error"]
        except Exception as e:  # noqa: BLE001 - không để lộ chi tiết nội bộ cho người dùng
            log.exception("Unhandled error")
            tracer.event("error", type=type(e).__name__, message=str(e))
            text, warnings = "Xin lỗi, đã có lỗi khi xử lý câu hỏi. Bạn vui lòng thử lại.", ["internal_error"]
        else:
            session.add_turn(question, text)
            maybe_summarize(self.llm, s, session)   # chỉ chạy khi lịch sử vượt ngân sách token
        tracer.set_io(output=text)
        usage = self._usage(budget, tracer)
        tracer.set_meta(route=route, warnings=warnings, **usage)
        tracer.flush()
        schedule_online_eval(self, question, text, route, evidence, tracer)   # chấm điểm nền (mặc định tắt)
        return Answer(text, route, evidence.sources_for(text), warnings, tracer.trace_id, usage, tracer.events)

    def ask_stream(self, question: str, session: Session | None = None, *, user_id: str | None = None,
                   confirm=None, verbose: bool = False, principal: Principal | None = None) -> Iterator[StreamEvent]:
        t0 = time.monotonic()
        first_token_time: float | None = None

        def mark_first_token():
            nonlocal first_token_time
            if first_token_time is None:
                first_token_time = time.monotonic()

        s = self.s
        if principal is not None:
            if user_id is not None and user_id != principal.user_id:
                raise ValueError("user_id must match the authenticated Principal.")
            user_id = principal.user_id
        session = session or Session(user_id=user_id, max_turns=s.history_turns)
        user_id = user_id or session.user_id
        tracer = Tracer(verbose=verbose, sink_dir=s.trace_dir)
        budget = Budget.from_settings(s)
        self = self._bind(tracer, budget)  # từ đây self.llm là bản đã bọc; budget được charge ngay cả ở chat_stream
        tracer.set_io(input=question)
        tracer.set_identity(user_id=user_id, session_id=session.id)   # để Langfuse gom theo Users/Sessions
        evidence = EvidenceStore()
        today = date.fromisoformat(s.today) if s.today else date.today()
        ctx = ToolContext(evidence=evidence, settings=s, today=today, user_id=user_id,
                          confirm=confirm, principal=principal)
        ctx.extras["budget"] = budget
        ctx.extras["tracer"] = tracer
        question = sanitize_user_input(question)
        warnings: list[str] = []
        full_text_chunks: list[str] = []
        route = "error"

        try:
            if not question:
                yield StreamEvent("status", {"stage": "clarify", "route": "clarify"})
                mark_first_token()
                msg = "Bạn muốn hỏi điều gì?"
                yield StreamEvent("token", {"chunk": msg})
                ttft_ms = round((first_token_time - t0) * 1000, 2)
                total_time_ms = round((time.monotonic() - t0) * 1000, 2)
                yield StreamEvent("done", {"answer": msg, "route": "clarify", "sources": [], "warnings": [],
                                           "ttft_ms": ttft_ms, "total_time_ms": total_time_ms, "session_id": session.id,
                                           "trace_id": tracer.trace_id, "langfuse_trace_id": tracer.lf_trace_id, "usage": {}})
                return

            history = session.history()
            hit = self.cache.lookup(question, history) if self.cache else None
            if hit:  # trả lời từ cache: không gọi LLM nào
                tracer.event("cache", hit=True, cache_kind=hit.kind, score=round(hit.score, 3), original_route=hit.route)
                yield StreamEvent("status", {"stage": "cache", "message": "Trả lời từ bộ nhớ đệm", "kind": hit.kind})
                mark_first_token()
                for w in re.split(r"(\s+)", hit.text):
                    if w:
                        yield StreamEvent("token", {"chunk": w})
                session.add_turn(question, hit.text)
                tracer.set_io(output=hit.text)
                tracer.set_meta(route="cache", cache=hit.kind)
                tracer.flush()
                total_ms = round((time.monotonic() - t0) * 1000, 2)
                ttft_ms = round((first_token_time - t0) * 1000, 2) if first_token_time else total_ms
                yield StreamEvent("done", {"answer": hit.text, "route": "cache", "sources": hit.sources, "warnings": ["cache_hit"],
                                           "ttft_ms": ttft_ms, "total_time_ms": total_ms, "tokens_per_second": None,
                                           "session_id": session.id, "trace_id": tracer.trace_id, "langfuse_trace_id": tracer.lf_trace_id,
                                           "usage": {"llm_calls": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}})
                return
            yield StreamEvent("status", {"stage": "routing", "message": "Đang định tuyến câu hỏi..."})
            decision = Router(self.llm, s, self.registry.describe(), tracer).route(question, history)
            route, q = decision.route, decision.standalone_question

            yield StreamEvent("status", {"stage": "routed", "route": route, "standalone_question": q, "reason": decision.reason})

            if route == "clarify":
                text = decision.clarifying_question or "Bạn có thể nói rõ hơn được không?"
                mark_first_token()
                yield StreamEvent("token", {"chunk": text})
                full_text_chunks.append(text)
            elif route == "direct":
                yield StreamEvent("status", {"stage": "generating", "message": "Đang trả lời trực tiếp..."})
                for chunk in self._direct_stream(question, history, ctx, budget):
                    mark_first_token()
                    yield StreamEvent("token", {"chunk": chunk})
                    full_text_chunks.append(chunk)
            elif route == "rag":
                yield StreamEvent("status", {"stage": "retrieving", "query": q})
                res = self.pipeline.retrieve(q)
                tracer.event("retrieve", query=q, found=len(res.passages), best=res.best_score,
                             **{k: v for k, v in res.debug.items() if k in ("fused", "reranked")})
                yield StreamEvent("status", {"stage": "retrieved", "passages_found": len(res.passages), "best_score": res.best_score})
                if not res.passages:
                    msg = "Mình không tìm thấy thông tin này trong tài liệu hiện có. Bạn có thể hỏi lại cụ thể hơn hoặc liên hệ phòng Đào tạo để được hỗ trợ."
                    mark_first_token()
                    yield StreamEvent("token", {"chunk": msg})
                    full_text_chunks.append(msg)
                else:
                    yield StreamEvent("status", {"stage": "generating", "message": "Đang tổng hợp thông tin từ tài liệu..."})
                    for chunk in self._rag_stream(q, res.passages, ctx, budget):
                        mark_first_token()
                        yield StreamEvent("token", {"chunk": chunk})
                        full_text_chunks.append(chunk)
            elif route == "plan":
                yield StreamEvent("status", {"stage": "planning", "message": "Đang lập kế hoạch..."})
                planner = Planner(self.llm, self.s, self.registry.describe(), tracer)
                steps = planner.make_plan(q, budget)
                yield StreamEvent("status", {"stage": "plan_steps", "steps": [{"id": st.id, "goal": st.goal, "tool": st.tool_hint} for st in steps]})
                results = PlanExecutor(self.llm, self.s, self.registry, planner, tracer).run(q, steps, ctx, budget)
                yield StreamEvent("status", {"stage": "synthesizing", "message": "Đang tổng hợp câu trả lời..."})
                for chunk in synthesize_stream(self.llm, self.s, q, results, ctx, budget):
                    mark_first_token()
                    yield StreamEvent("token", {"chunk": chunk})
                    full_text_chunks.append(chunk)
            else:
                route = "agent"
                yield StreamEvent("status", {"stage": "agent", "message": "Agent đang thực thi (ReAct)..."})
                text = self._agent(q, history, ctx, tracer, budget)
                mark_first_token()
                for w in re.split(r"(\s+)", text):
                    if w:
                        yield StreamEvent("token", {"chunk": w})
                full_text_chunks.append(text)

            final_text = "".join(full_text_chunks)
            final_text, w = self._finalize(q, final_text, route, ctx, tracer, budget)
            warnings += w
            if self.cache:
                self.cache.store(question, history, final_text, route, evidence.sources_for(final_text), warnings, tracer.events)
        except LLMError as e:
            log.exception("LLM error")
            tracer.event("error", type="LLMError", message=str(e))
            err_msg = "Xin lỗi, hệ thống AI đang gặp sự cố. Bạn vui lòng thử lại sau."
            mark_first_token()
            yield StreamEvent("token", {"chunk": err_msg})
            final_text, warnings = err_msg, ["llm_error"]
        except Exception as e:
            log.exception("Unhandled error")
            tracer.event("error", type=type(e).__name__, message=str(e))
            err_msg = "Xin lỗi, đã có lỗi khi xử lý câu hỏi. Bạn vui lòng thử lại."
            mark_first_token()
            yield StreamEvent("token", {"chunk": err_msg})
            final_text, warnings = err_msg, ["internal_error"]
        else:
            session.add_turn(question, final_text)
            maybe_summarize(self.llm, s, session)   # chỉ chạy khi lịch sử vượt ngân sách token

        tracer.set_io(output=final_text)
        total_time_ms = round((time.monotonic() - t0) * 1000, 2)
        ttft_ms = round((first_token_time - t0) * 1000, 2) if first_token_time else total_time_ms
        usage = self._usage(budget, tracer)

        gen_duration_s = (total_time_ms - ttft_ms) / 1000.0
        tps = round(usage["output_tokens"] / gen_duration_s, 2) if (gen_duration_s > 0.05 and usage["output_tokens"] > 0) else None
        tracer.set_meta(route=route, warnings=warnings, ttft_ms=ttft_ms, total_time_ms=total_time_ms, **usage)
        tracer.flush()
        schedule_online_eval(self, question, final_text, route, evidence, tracer)   # chấm điểm nền (mặc định tắt)

        yield StreamEvent("done", {
            "answer": final_text,
            "route": route,
            "sources": evidence.sources_for(final_text),
            "warnings": warnings,
            "ttft_ms": ttft_ms,
            "total_time_ms": total_time_ms,
            "tokens_per_second": tps,
            "session_id": session.id,
            "trace_id": tracer.trace_id, "langfuse_trace_id": tracer.lf_trace_id,
            "usage": usage
        })

    # ------------------------------------------------------------------ các route
    def _direct(self, question, history, ctx, budget) -> str:
        resp = self.llm.chat([*history, Message("user", question)], system=prompts.direct_system(ctx.today.isoformat(), self.s.domain),
                             model=self.s.fast_model, max_tokens=self.s.max_output_tokens)
        budget.charge_llm(resp.usage)
        return resp.text.strip()

    def _direct_stream(self, question, history, ctx, budget):
        for chunk in self.llm.chat_stream([*history, Message("user", question)],
                                          system=prompts.direct_system(ctx.today.isoformat(), self.s.domain),
                                          model=self.s.fast_model, max_tokens=self.s.max_output_tokens):
            yield chunk

    def _rag_stream(self, q, passages, ctx, budget):
        blocks = "\n".join(f'<document id="{ctx.evidence.add(p)}" source="{p.label}">\n{p.text}\n</document>' for p in passages)
        for chunk in self.llm.chat_stream([Message("user", f"<question>{q}</question>\n{blocks}")],
                                          system=prompts.rag_answer_system(ctx.today.isoformat(), self.s.domain),
                                          model=self.s.main_model, max_tokens=self.s.max_output_tokens):
            yield chunk

    def _rag(self, q, ctx, tracer, budget) -> str:
        """Pipeline cố định (Advanced RAG): retrieve -> trả lời bám tài liệu. Rẻ, nhanh, dễ đoán."""
        res = self.pipeline.retrieve(q)
        tracer.event("retrieve", query=q, found=len(res.passages), best=res.best_score, **{k: v for k, v in res.debug.items() if k in ("fused", "reranked")})
        if not res.passages:  # không đoạn nào đủ liên quan => không gọi LLM sinh, tránh bịa
            return "Mình không tìm thấy thông tin này trong tài liệu hiện có. Bạn có thể hỏi lại cụ thể hơn hoặc liên hệ phòng Đào tạo để được hỗ trợ."
        blocks = "\n".join(f'<document id="{ctx.evidence.add(p)}" source="{p.label}">\n{p.text}\n</document>' for p in res.passages)
        resp = self.llm.chat([Message("user", f"<question>{q}</question>\n{blocks}")], system=prompts.rag_answer_system(ctx.today.isoformat(), self.s.domain),
                             model=self.s.main_model, max_tokens=self.s.max_output_tokens)
        budget.charge_llm(resp.usage)
        return resp.text.strip()

    def _agent(self, q, history, ctx, tracer, budget) -> str:
        spec = AgentSpec("agent", prompts.agent_system(ctx.today.isoformat(), self.s.domain), self.registry, self.s.main_model, self.s.react_max_steps)
        run = ReActAgent(self.llm, spec, tracer, self.s).run([*history, Message("user", q)], ctx, budget)
        tracer.event("agent_done", status=run.status, stop=run.stop, steps=run.steps, tool_calls=run.tool_calls)
        return run.text

    def _plan(self, q, ctx, tracer, budget) -> str:
        planner = Planner(self.llm, self.s, self.registry.describe(), tracer)
        steps = planner.make_plan(q, budget)
        results = PlanExecutor(self.llm, self.s, self.registry, planner, tracer).run(q, steps, ctx, budget)
        return synthesize(self.llm, self.s, q, results, ctx, budget)

    # ------------------------------------------------------------------ kiểm tra cuối + reflection
    def _finalize(self, q, answer, route, ctx, tracer, budget) -> tuple[str, list[str]]:
        ev, warnings = ctx.evidence, []
        use_critic = len(ev) > 0 and (self.s.critic_mode == "always" or (self.s.critic_mode == "auto" and route in ("agent", "plan")))
        critic = Critic(self.llm, self.s, tracer)
        for attempt in range(self.s.max_reflections + 1):
            issues = ev.check_citations(answer)  # 1) kiểm tra xác định, miễn phí
            verdict = critic.review(q, answer, ev, budget) if use_critic and not budget.exhausted() else None  # 2) LLM critic
            problems = issues + (verdict.issues if verdict and verdict.verdict == "revise" else [])
            needs_fix = bool(issues) or bool(verdict and verdict.verdict == "revise")
            tracer.event("check", attempt=attempt, citation_issues=issues, critic=verdict.verdict if verdict else "skipped")
            if not needs_fix:
                return answer, warnings
            if attempt == self.s.max_reflections or budget.exhausted():
                answer = ev.strip_unknown(answer)  # không để lọt trích dẫn bịa
                warnings += problems or ["chưa qua kiểm tra"]
                return (answer + CAVEAT if verdict and verdict.verdict == "revise" else answer), warnings
            feedback = "; ".join(problems) + (f". {verdict.feedback}" if verdict and verdict.feedback else "")
            answer = critic.revise(q, answer, feedback, ev, budget)
        return answer, warnings
