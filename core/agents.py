import json
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Optional

from core.config import MAX_AGENT_STEPS, PRIMARY_MODEL, PRIMARY_PROVIDER
from core.database import add_message, get_messages, record_task
from core.logger import get_logger
from core.memory import load_all_memory
from core.providers import UnifiedProvider
from core.safety import task_controller
from live_bus import emit_event

log = get_logger("agents")


class SpecializedAgent:
    """Base autonomous tool-using specialist agent with loop guard & cancellation."""

    def __init__(self, name: str, role_prompt: str, tools: list[Callable], max_steps: int = 8):
        self.name = name
        self.role_prompt = role_prompt
        self.tools = tools
        self.tool_map = {fn.__name__: fn for fn in tools}
        self.max_steps = max_steps

    def run(
        self,
        goal: str,
        provider_name: str = PRIMARY_PROVIDER,
        model_name: str = PRIMARY_MODEL,
        context_summary: str = "",
        on_token: Optional[Callable[[str], None]] = None,
        extra_parts: Optional[list[Any]] = None,
    ) -> str:
        emit_event("tool", f"🤖 [{self.name}] কাজ শুরু করেছে: {goal[:90]}")
        llm = UnifiedProvider(provider=provider_name, model=model_name)

        now_str = datetime.now().strftime("%Y-%m-%d %I:%M %p")
        sys_prompt = (
            f"You are {self.name}.\n"
            f"{self.role_prompt}\n"
            f"Current Time: {now_str}\n"
            f"Strict Rule: Never claim an action succeeded without actually calling the tool and verifying its output.\n"
        )
        if context_summary:
            sys_prompt += f"\nContext:\n{context_summary}\n"

        messages = [{"role": "user", "content": goal}]

        for step in range(1, self.max_steps + 1):
            if task_controller.is_stopped() or not task_controller.wait_if_paused():
                return f"⏹️ [{self.name}] ইউজারের নির্দেশে টাস্ক থামানো হয়েছে।"

            resp = None
            for attempt in range(1, 4):
                try:
                    resp = llm.generate(
                        system_instruction=sys_prompt,
                        messages=messages,
                        tools=self.tools,
                        on_token=on_token if step == 1 or not resp else None,
                        extra_parts=extra_parts if step == 1 else None,
                    )
                    break
                except Exception as e:
                    err = str(e)
                    log.warning("[%s] Provider error (attempt %d/3): %s", self.name, attempt, err)
                    if ("503" in err or "429" in err or "UNAVAILABLE" in err) and attempt < 3:
                        emit_event("info", f"⏳ সার্ভার ব্যস্ত, ২ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                        time.sleep(2)
                    else:
                        return f"⚠️ [{self.name}] এরর: {err}"

            if not resp:
                return f"⚠️ [{self.name}] কোনো উত্তর পাওয়া যায়নি।"

            if not resp.tool_calls:
                # Stream text if on_token wasn't called during tool-less final turn
                return resp.text or "✅ কাজটি সম্পন্ন হয়েছে।"

            # Record assistant tool calls (preserve raw_parts for Gemini thought_signature)
            messages.append({
                "role": "assistant",
                "content": resp.text,
                "raw_parts": resp.raw,
                "tool_calls": [{"id": tc.id, "name": tc.name, "args": tc.args} for tc in resp.tool_calls],
            })

            # Execute each tool call and collect verified results
            tool_results = []
            for tc in resp.tool_calls:
                if task_controller.is_stopped():
                    return f"⏹️ [{self.name}] টাস্ক থামানো হয়েছে।"
                fn = self.tool_map.get(tc.name)
                if not fn:
                    output = f"⚠️ Unknown tool: {tc.name}"
                else:
                    try:
                        output = fn(**(tc.args or {}))
                    except Exception as ex:
                        output = f"❌ Tool '{tc.name}' error: {ex}"
                tool_results.append({"id": tc.id, "name": tc.name, "output": str(output)})

            messages.append({"role": "user", "tool_results": tool_results})

        return f"⚠️ [{self.name}] সর্বোচ্চ {self.max_steps} ধাপ শেষ হয়েছে।"


class MultiAgentOrchestrator:
    """Coordinates specialized Planner, Coding, Research, Browser, Debugging, Testing, and Reviewer agents."""

    def __init__(self, all_tools: list[Callable]):
        self.all_tools = all_tools
        self.tool_map = {fn.__name__: fn for fn in all_tools}

        def _pick(*names):
            return [self.tool_map[n] for n in names if n in self.tool_map]

        self.agents: dict[str, SpecializedAgent] = {
            "planner": SpecializedAgent(
                "PlannerAgent",
                "Break complex goals into clear, ordered, actionable steps and output a concise checklist via update_task_plan.",
                _pick("update_task_plan", "scan_project_tree", "get_memory", "search_memory"),
                max_steps=4,
            ),
            "coder": SpecializedAgent(
                "CodingAgent",
                "Read, search, write, patch, refactor, and organize project files safely. Always read before patching and explain changes clearly.",
                _pick("scan_project_tree", "search_in_files", "read_file", "write_file", "patch_file", "delete_file", "move_file", "restore_checkpoint", "clone_or_build_design_fast", "save_elementor_json_template"),
                max_steps=10,
            ),
            "researcher": SpecializedAgent(
                "ResearchAgent",
                "Search the web, inspect URLs, read uploaded PDF/DOCX/CSV/JSON/TXT documents, and query persistent memory.",
                _pick("web_search_and_read", "read_document", "search_in_files", "get_memory", "search_memory", "save_memory"),
                max_steps=6,
            ),
            "browser": SpecializedAgent(
                "BrowserAgent",
                "Automate real browser tabs using Playwright: navigate, click, type, inspect DOM/errors, take screenshots, or run CMS worker.",
                _pick("browser_open", "browser_click", "browser_type", "browser_inspect", "browser_tabs", "analyze_reference_or_client_site", "autonomous_wordpress_or_cms_worker"),
                max_steps=8,
            ),
            "debugger": SpecializedAgent(
                "DebuggingAgent",
                "Diagnose errors by reading files, searching stack traces, running commands, patching bugs, and verifying the fix.",
                _pick("read_file", "search_in_files", "patch_file", "run_dev_command", "run_tests", "restore_checkpoint"),
                max_steps=8,
            ),
            "tester": SpecializedAgent(
                "TestingAgent",
                "Run automated tests and dev commands, inspect exit codes and stderr, and verify features actually pass.",
                _pick("run_tests", "run_dev_command", "read_file", "browser_inspect"),
                max_steps=6,
            ),
            "reviewer": SpecializedAgent(
                "ReviewerAgent",
                "Review code quality, security, error handling, and edge cases across modified files without making unverified claims.",
                _pick("scan_project_tree", "search_in_files", "read_file"),
                max_steps=5,
            ),
            "wp_researcher": SpecializedAgent(
                "WordPressResearchAgent",
                "Inspect connected WordPress sites, active theme, plugins, page builder, and discover Novamira MCP abilities before any modification.",
                _pick("wp_list_sites", "wp_select_default_site", "wp_connect_and_discover", "wp_list_abilities", "wp_execute_ability", "wp_rest_request", "wp_verify_page_in_browser"),
                max_steps=8,
            ),
            "wp_developer": SpecializedAgent(
                "WordPressDevelopmentAgent",
                "Execute real WordPress changes using discovered Novamira MCP abilities (PHP, files, pages, menus, themes, plugins) and REST API. Never invent tools; inspect schemas first.",
                _pick("wp_list_abilities", "wp_execute_ability", "wp_rest_request", "wp_verify_page_in_browser", "save_memory"),
                max_steps=10,
            ),
            "php_debugger": SpecializedAgent(
                "PHPDebuggingAgent",
                "Inspect WordPress debug logs, PHP files, and plugin conflicts via Novamira MCP abilities, patch errors safely, and re-verify.",
                _pick("wp_list_abilities", "wp_execute_ability", "wp_verify_page_in_browser"),
                max_steps=8,
            ),
            "elementor_specialist": SpecializedAgent(
                "ElementorSpecialist",
                "Inspect existing Elementor/Elementor Pro page data (_elementor_data), preserve layout & responsive settings, update widgets/JSON, and verify in browser.",
                _pick("wp_list_abilities", "wp_execute_ability", "wp_rest_request", "save_elementor_json_template", "wp_verify_page_in_browser"),
                max_steps=10,
            ),
            "gutenberg_specialist": SpecializedAgent(
                "GutenbergSpecialist",
                "Inspect and modify WordPress Gutenberg block markup cleanly via REST/MCP and verify rendering in browser.",
                _pick("wp_list_abilities", "wp_execute_ability", "wp_rest_request", "wp_verify_page_in_browser"),
                max_steps=8,
            ),
            "woocommerce_specialist": SpecializedAgent(
                "WooCommerceSpecialist",
                "Manage WooCommerce products, categories, prices, inventory, shipping, taxes, and debug checkout/cart issues. Never process real payments, refunds, or customer emails without approval.",
                _pick("wp_list_abilities", "wp_execute_ability", "wp_rest_request", "wp_verify_page_in_browser"),
                max_steps=8,
            ),
            "browser_qa": SpecializedAgent(
                "BrowserTestingAgent",
                "Verify modified WordPress pages in real Playwright browser: check HTTP status, JS console errors, broken images, mobile responsiveness, and capture before/after screenshots.",
                _pick("wp_verify_page_in_browser", "browser_open", "browser_inspect"),
                max_steps=6,
            ),
            "security_reviewer": SpecializedAgent(
                "SecurityReviewAgent",
                "Audit WordPress code, PHP changes, and plugin permissions for security vulnerabilities before finalizing.",
                _pick("wp_list_abilities", "wp_execute_ability", "wp_rest_request"),
                max_steps=5,
            ),
        }

    def delegate_to_agent(self, agent_role: str, task_description: str) -> str:
        """বিশেষজ্ঞ সাব-এজেন্টকে (planner, coder, researcher, browser, debugger, tester, reviewer) নির্দিষ্ট কাজ দেয়।"""
        role_key = (agent_role or "").strip().lower()
        agent = self.agents.get(role_key)
        if not agent:
            return f"⚠️ Unknown agent '{agent_role}'. Available: {', '.join(self.agents.keys())}"
        return agent.run(task_description)

    def run_conversation_turn(
        self,
        conversation_id: str,
        user_message: str,
        provider_name: str = PRIMARY_PROVIDER,
        model_name: str = PRIMARY_MODEL,
        bridge_mode: str = "LOCAL-DIRECT",
        has_wp_api: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        extra_parts: Optional[list[Any]] = None,
    ) -> str:
        task_id = str(uuid.uuid4())[:8]
        task_controller.start(user_message)
        record_task(task_id, conversation_id, user_message[:200], "orchestrator", "running")
        add_message(conversation_id, "user", user_message, agent_name="user")

        try:
            history = get_messages(conversation_id, limit=18)
            saved_memory = load_all_memory()
            mem_ctx = json.dumps(saved_memory, ensure_ascii=False)[:3500] if saved_memory else "কোনো তথ্য নেই।"
            now_str = datetime.now().strftime("%Y-%m-%d %I:%M %p")

            system_instruction = f"""
তুমি Jarvis — Claude ও Google Antigravity-স্টাইলের একজন সিনিয়র AI ডেভেলপমেন্ট অ্যাসিস্ট্যান্ট ও অটোনোমাস অর্কেস্ট্রেটর।
ইউজারের ভাষা (বাংলা, বাংলিশ, বা ইংরেজি) বুঝে পরিষ্কার, সংক্ষিপ্ত ও নির্ভুলভাবে উত্তর দাও।

বর্তমান তথ্য:
- বর্তমান সময়: {now_str}
- প্রোভাইডার/মডেল: {provider_name} / {model_name}
- ডিভাইস ব্রিজ স্ট্যাটাস: {bridge_mode}
- WordPress API সেট: {has_wp_api}
- সেভ করা মেমোরি: {mem_ctx}

মূল নিয়ম:
১. **কখনোই কাজ না করে "হয়ে গেছে" বলবে না।** টুল চালিয়ে আসল রেজাল্ট যাচাই করে উত্তর দেবে।
২. **না-বাচক নির্দেশ মানা:** ইউজার যদি বলে "ওপেন করিও না / don't open", তাহলে কখনোই ওই টুল চালাবে না।
৩. **মাল্টি-এজেন্ট ডেলিগেশন (`delegate_to_agent`):** বড় কোডিং, ডিবাগিং, টেস্টিং, রিসার্চ বা WordPress কাজে `planner`, `coder`, `researcher`, `browser`, `debugger`, `tester`, `reviewer`, `wp_researcher`, `wp_developer`, `php_debugger`, `elementor_specialist`, `gutenberg_specialist`, `woocommerce_specialist`, `browser_qa`, `security_reviewer` এজেন্ট ব্যবহার করো।
৪. **WordPress & Novamira MCP (সর্বোচ্চ অগ্রাধিকার):**
   - ইউজার বাংলায় ওয়েবসাইটের কাজ বললে: প্রথমে `wp_list_sites` / `wp_list_abilities` দিয়ে আসল সাইট, পেজ বিল্ডার ও Novamira MCP টুল স্কিমা দেখে নাও।
   - কখনোই অনুমান করে টুল বানাবে না বা শুধু কোড দিয়ে থেমে যাবে না — `wp_execute_ability` বা `wp_rest_request` দিয়ে আসল পরিবর্তন করো।
   - পরিবর্তন করার আগে ও পরে `wp_verify_page_in_browser` দিয়ে ব্রাউজারে আসল পেজ ও মোবাইল রেসপনসিভ যাচাই করে বাংলায় রিপোর্ট দাও।
৪. **সময় অনুযায়ী কাজ (`schedule_task`):** নির্দিষ্ট সময়ে কাজ করতে বললে অবশ্যই `schedule_task` ব্যবহার করবে।
৫. **কোডিং ও ডকুমেন্ট:** `read_file`, `patch_file`, `write_file`, `delete_file`, `search_in_files`, `read_document` (PDF/DOCX/CSV/JSON), `run_dev_command`, `run_tests`, `restore_checkpoint` ব্যবহার করো।
৬. **ব্রাউজার ও পিসি:** `browser_open`/`browser_click`/`browser_type`/`browser_inspect`, এবং পিসি কন্ট্রোলে `open_pc_app`, `control_volume`, `control_media`, `take_pc_screenshot`, `pc_quick_action`, `play_youtube`, `send_whatsapp_message`, `make_whatsapp_call` চালাও।
"""
            tools_with_delegate = list(self.all_tools) + [self.delegate_to_agent]
            tool_map = {fn.__name__: fn for fn in tools_with_delegate}

            # Build message list from conversation history
            llm_messages = [
                {"role": m["role"], "content": m["content"]}
                for m in history
            ]

            llm = UnifiedProvider(provider=provider_name, model=model_name)
            final_text = ""

            for step in range(1, MAX_AGENT_STEPS + 1):
                if task_controller.is_stopped() or not task_controller.wait_if_paused():
                    final_text = "⏹️ টাস্ক থামানো হয়েছে।"
                    record_task(task_id, conversation_id, user_message[:200], "orchestrator", "stopped", final_text)
                    add_message(conversation_id, "assistant", final_text, agent_name="orchestrator")
                    return final_text

                resp = None
                for attempt in range(1, 4):
                    try:
                        resp = llm.generate(
                            system_instruction=system_instruction,
                            messages=llm_messages,
                            tools=tools_with_delegate,
                            on_token=on_token,
                            extra_parts=extra_parts if step == 1 else None,
                        )
                        break
                    except Exception as e:
                        err = str(e)
                        log.warning("Orchestrator provider error (attempt %d/3): %s", attempt, err)
                        if ("503" in err or "429" in err or "UNAVAILABLE" in err) and attempt < 3:
                            emit_event("info", f"⏳ সার্ভার ব্যস্ত, ২ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                            time.sleep(2)
                        else:
                            final_text = f"⚠️ এরর: {err}"
                            record_task(task_id, conversation_id, user_message[:200], "orchestrator", "failed", final_text)
                            add_message(conversation_id, "assistant", final_text, agent_name="orchestrator")
                            return final_text

                if not resp.tool_calls:
                    final_text = resp.text or "কাজটি সম্পন্ন হয়েছে।"
                    break

                llm_messages.append({
                    "role": "assistant",
                    "content": resp.text,
                    "raw_parts": resp.raw,
                    "tool_calls": [{"id": tc.id, "name": tc.name, "args": tc.args} for tc in resp.tool_calls],
                })

                tool_results = []
                for tc in resp.tool_calls:
                    if task_controller.is_stopped():
                        final_text = "⏹️ টাস্ক থামানো হয়েছে।"
                        record_task(task_id, conversation_id, user_message[:200], "orchestrator", "stopped", final_text)
                        add_message(conversation_id, "assistant", final_text, agent_name="orchestrator")
                        return final_text
                    fn = tool_map.get(tc.name)
                    if not fn:
                        out = f"⚠️ Unknown tool: {tc.name}"
                    else:
                        try:
                            out = fn(**(tc.args or {}))
                        except Exception as ex:
                            out = f"❌ Tool '{tc.name}' error: {ex}"
                    tool_results.append({"id": tc.id, "name": tc.name, "output": str(out)})

                llm_messages.append({"role": "user", "tool_results": tool_results})
            else:
                final_text = f"⚠️ সর্বোচ্চ {MAX_AGENT_STEPS} ধাপ শেষ হয়েছে।"

            record_task(task_id, conversation_id, user_message[:200], "orchestrator", "done", final_text[:300])
            add_message(conversation_id, "assistant", final_text, agent_name="orchestrator")
            return final_text
        finally:
            task_controller.finish()
