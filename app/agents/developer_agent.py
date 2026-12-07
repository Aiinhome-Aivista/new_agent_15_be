"""
DeveloperAgent — Step 3
Uses the implementation map from RepoAnalysisAgent to generate code changes.
Now supports multi-repo: each change carries a `target_repo` field so
BranchPRAgent can route commits to the correct repository.
Can receive QA feedback for rework cycles.
"""
import os
import re
import json
import logging
from app.agents.base_agent import BaseAgent, AgentResult
from app.services.llm_service import LLMService
from app.utils.json_utils import parse_llm_json


DEVELOPER_PROMPT_TEMPLATE = """You are a senior full-stack software engineer.
Implement the required changes for the following story adhering strictly to the architecture and patterns of the repository.

STORY:
Title: {title}
Description: {description}
Acceptance Criteria: {acceptance_criteria}

TARGET REPOSITORIES:
{repo_names_list}

IMPLEMENTATION MAP:
Context: {context_summary}
Files to Modify: {files_to_modify}
Patterns to Follow: {patterns_found}
Implementation Notes: {implementation_notes}

{existing_code_section}

{reference_section}

{rework_section}

INSTRUCTIONS:
1. STRICT REAL CODE MANDATE: Zero placeholders, zero ellipsis (...), zero mock comments (such as '# rest of code here'), and zero fictitious file names.
2. EXISTING API vs NEW API IMPLEMENTATION MANDATE:
   - If modifying an existing file: You MUST preserve 100% of all preexisting endpoints, routes, helper functions, classes, imports, and docstrings. Do NOT omit or remove any preexisting code. Cleanly integrate the requested updates alongside existing code.
   - If building a new API/feature: Create a new dedicated file/module (or cleanly register the new route) as indicated by the Implementation Map. DO NOT alter or wipe out existing APIs.
   - DELETION RULE: Never delete or remove any preexisting functions or routes unless the story Acceptance Criteria explicitly and specifically commands their deprecation/deletion.
3. For every file being created or modified, provide the `full_content` field containing the COMPLETE, 100% PRODUCTION-READY source code for the entire file (including all preserved existing code).
4. Strictly fulfill every Acceptance Criterion and add real automated test cases covering valid scenarios, error handling, edge cases, and regression checks.
5. SEPARATE PR DESCRIPTIONS: You must generate a highly detailed, separate Pull Request description for EACH repository you modify. Do NOT copy-paste the same description for both repos. In the `pr_descriptions` object, use the exact repository name as the key, and write a thorough explanation of what was changed in that specific repo, the technical reasoning, and how it addresses the ACs.
6. MULTI-REPO MANDATE: For EVERY change entry, include `"target_repo"` set to the exact repository name from TARGET REPOSITORIES where that file belongs. If only one repo is listed, still include the field.
7. REPOSITORY AWARENESS (CRITICAL): Read the Tech Stack / Root Files provided in the TARGET REPOSITORIES list. You MUST strictly route backend logic/files to the Backend repo and frontend logic/files to the Frontend repo. Never mix them.
8. TECHNICAL RATIONALE (WHY): In the `description` field for every change entry, you must explicitly state WHAT was changed AND WHY it was changed (the architectural justification and functional necessity) so it is fully captured in the audit evidence.

Respond in this exact JSON format:
{{
  "summary": "Global summary of all changes made across the entire story and technical rationale",
  "pr_descriptions": {{
    "devaa_expense_fe": "Detailed PR description explaining EXACTLY what was changed in the frontend repo, why, and how it addresses the AC.",
    "devaa_expense_be": "Detailed PR description explaining EXACTLY what was changed in the backend repo, why, and how it addresses the AC."
  }},
  "changes": [
    {{
      "target_repo": "repo-name-here",
      "file": "path/to/file.py",
      "action": "create|modify|delete",
      "description": "Clear explanation of what was changed and WHY it was changed",
      "code_snippet": "Key diff or function modified",
      "full_content": "The COMPLETE working source code of the entire file",
      "satisfies_criteria": ["criterion 1", "criterion 2"]
    }}
  ],
  "total_files_changed": 2,
  "ready_for_validation": true
}}

Respond ONLY with the JSON object."""

REWORK_SECTION_TEMPLATE = """
⚠️ REWORK CYCLE — QA REJECTION FEEDBACK (Iteration {iteration}):
The previous implementation was rejected by QA with these comments:
{qa_feedback}

You MUST address ALL of the above QA comments in this implementation.
"""


class DeveloperAgent(BaseAgent):
    agent_name = "Developer"

    @staticmethod
    def _sanitize_filename_part(text: str, max_len: int = 75) -> str:
        """Convert arbitrary story key/title into a clean, readable Windows-safe filename token."""
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', ' ', str(text or '').strip())
        cleaned = re.sub(r'[\s]+', '_', cleaned)
        cleaned = re.sub(r'_+', '_', cleaned).strip('._ ')
        if len(cleaned) > max_len:
            truncated = cleaned[:max_len]
            if '_' in truncated and truncated.rfind('_') > max_len // 2:
                truncated = truncated[:truncated.rfind('_')]
            cleaned = truncated.strip('._ ')
        return cleaned

    def _build_llm_context_filename(
        self,
        story_key: str,
        title: str,
        workflow_id: int,
        story_id: int,
        loop_iteration: int,
    ) -> str:
        """Build an easily recognizable title-wise `.md` filename for the LLM context artifact."""
        safe_key = self._sanitize_filename_part(story_key, max_len=30)
        safe_title = self._sanitize_filename_part(title, max_len=75) or f"story_{story_id}"

        parts = []
        if safe_key:
            parts.append(safe_key)
        parts.append(safe_title)
        parts.append(f"wf{workflow_id}")
        if not safe_key and story_id:
            parts.append(f"story{story_id}")
        parts.append(f"iter{loop_iteration}")
        return "_".join(parts) + ".md"

    @staticmethod
    def _collect_llm_usage(
        prompt_text: str,
        response_text: str,
        system_instruction: str = "",
        previous_usage: dict | None = None,
    ) -> dict:
        """Read exact token usage from `LLMService.get_last_usage()` with char/4 fallback."""
        last_usage = None
        if hasattr(LLMService, "get_last_usage"):
            last_usage = LLMService.get_last_usage()

        if isinstance(last_usage, dict) and (
            last_usage.get("total_tokens") or last_usage.get("input_tokens") or last_usage.get("output_tokens")
        ):
            in_tok = int(last_usage.get("input_tokens") or 0)
            out_tok = int(last_usage.get("output_tokens") or 0)
            tot_tok = int(last_usage.get("total_tokens") or 0) or (in_tok + out_tok)
            model_name = last_usage.get("model") or ""
            is_est = bool(last_usage.get("is_estimated", False))
        else:
            in_tok = (len(prompt_text or "") + len(system_instruction or "")) // 4
            out_tok = len(response_text or "") // 4
            tot_tok = in_tok + out_tok
            model_name = ""
            is_est = True

        if previous_usage:
            return {
                "model": model_name or previous_usage.get("model", ""),
                "input_tokens": int(previous_usage.get("input_tokens", 0)) + in_tok,
                "output_tokens": int(previous_usage.get("output_tokens", 0)) + out_tok,
                "total_tokens": int(previous_usage.get("total_tokens", 0)) + tot_tok,
                "is_estimated": bool(previous_usage.get("is_estimated", False) or is_est),
                "llm_calls": int(previous_usage.get("llm_calls", 1)) + 1,
            }

        return {
            "model": model_name,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tot_tok,
            "is_estimated": is_est,
            "llm_calls": 1,
        }

    def _save_llm_context_markdown(
        self, context: dict, prompt: str, system_instruction: str, title: str,
        description: str, acceptance_criteria: str, repo_names_list: str,
        impl_map: dict, existing_code_section: str, reference_section: str,
        rework_section: str, loop_iteration: int, token_usage: dict | None = None
    ) -> str:
        """
        Saves the structured development JSON context and full raw prompt to
        `backend/llm_context/` as a readable, title-named Markdown file.
        """
        try:
            from app.utils.time_utils import get_ist_now
            timestamp = get_ist_now().strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            from datetime import datetime
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        story = context.get('story')
        story_id = getattr(story, 'id', None) or (story.get('id', 0) if isinstance(story, dict) else 0)
        story_key = (
            getattr(story, 'jira_story_key', None)
            or getattr(story, 'external_task_id', None)
            or (story.get('jira_story_key') or story.get('external_task_id') if isinstance(story, dict) else None)
            or ''
        )
        workflow_id = context.get('workflow_id', 0)
        qa_feedback = context.get('qa_feedback')

        llm_context_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'llm_context'))
        os.makedirs(llm_context_dir, exist_ok=True)

        files_to_modify_val = impl_map.get('files_to_modify', [])
        files_to_modify_str = json.dumps(files_to_modify_val, indent=2) if isinstance(files_to_modify_val, (list, dict)) else str(files_to_modify_val)

        patterns_found_val = impl_map.get('patterns_found', [])
        patterns_found_str = json.dumps(patterns_found_val, indent=2) if isinstance(patterns_found_val, (list, dict)) else str(patterns_found_val)

        target_repos_list = [
            line.strip().lstrip('-').strip()
            for line in (repo_names_list or '').splitlines()
            if line.strip()
        ]
        est_input_tokens = (len(prompt or "") + len(system_instruction or "")) // 4
        if token_usage:
            in_tok = int(token_usage.get("input_tokens", 0) or 0)
            out_tok = int(token_usage.get("output_tokens", 0) or 0)
            tot_tok = int(token_usage.get("total_tokens", 0) or 0) or (in_tok + out_tok)
            is_est = bool(token_usage.get("is_estimated", False))
            prefix = "~" if is_est else ""
            suffix = " (estimated)" if is_est else ""
            calls_note = f" across {token_usage['llm_calls']} LLM calls" if token_usage.get("llm_calls", 1) > 1 else ""
            total_tokens_display = f"{prefix}{tot_tok:,}{suffix}{calls_note}"
            input_tokens_display = f"{prefix}{in_tok:,}{suffix}"
            output_tokens_display = f"{prefix}{out_tok:,}{suffix}"
            model_display = token_usage.get("model") or "N/A"
        else:
            in_tok = est_input_tokens
            out_tok = 0
            tot_tok = est_input_tokens
            is_est = True
            total_tokens_display = f"~{est_input_tokens:,} (estimated input; awaiting LLM response)"
            input_tokens_display = f"~{est_input_tokens:,} (estimated)"
            output_tokens_display = "Pending..."
            model_display = "Pending..."

        development_payload = {
            "generated_at_ist": timestamp,
            "workflow_id": workflow_id,
            "story_id": story_id,
            "story_key": story_key or None,
            "title": title,
            "description": description or "",
            "acceptance_criteria": acceptance_criteria or "",
            "loop_iteration": loop_iteration,
            "target_repositories": target_repos_list,
            "implementation_map": {
                "context_summary": impl_map.get('context_summary', ''),
                "files_to_modify": files_to_modify_val,
                "patterns_found": patterns_found_val,
                "implementation_notes": impl_map.get('implementation_notes', ''),
            },
            "qa_feedback": qa_feedback or None,
            "llm_request": {
                "agent_name": self.agent_name,
                "model": token_usage.get("model") if token_usage else None,
                "expect_json": True,
                "system_instruction": system_instruction,
                "prompt_chars": len(prompt),
                "estimated_input_tokens": est_input_tokens,
                "input_tokens": in_tok,
                "output_tokens": out_tok if token_usage else None,
                "total_tokens": tot_tok,
                "tokens_estimated": is_est,
                "llm_calls": token_usage.get("llm_calls", 1) if token_usage else 0,
            },
        }
        payload_json_str = json.dumps(development_payload, indent=2, ensure_ascii=False, default=str)

        md_content = f"""# 🚀 DEVAA Developer Agent — LLM Development Context
- **Generated At**: {timestamp} (IST)
- **Story Key**: {story_key or 'N/A'}
- **Story Title**: {title}
- **Workflow ID**: #{workflow_id}
- **Story ID**: #{story_id}
- **Iteration**: {loop_iteration}
- **Model Used**: {model_display}
- **Total Tokens**: {total_tokens_display}
- **Input (Prompt) Tokens**: {input_tokens_display}
- **Output (Completion) Tokens**: {output_tokens_display}
- **Total Prompt Characters**: {len(prompt):,} chars (~{est_input_tokens:,} est. input tokens)

---

## 📦 Structured Development Payload JSON (Sent to LLM)
```json
{payload_json_str}
```

---

## 📋 Story Details
- **Title**: {title}
- **Description**:
{description or '_No description provided._'}

- **Acceptance Criteria**:
{acceptance_criteria or '_No acceptance criteria provided._'}

---

## 🎯 Target Repositories
{repo_names_list}

---

## 🗺️ Implementation Map (from RepoAnalysisAgent)
- **Context Summary**:
{impl_map.get('context_summary', 'No context available')}

- **Files to Modify**:
```json
{files_to_modify_str}
```

- **Patterns to Follow**:
```json
{patterns_found_str}
```

- **Implementation Notes**:
{impl_map.get('implementation_notes', 'None')}

---

## 🧠 Existing Repository Code Context (ChromaDB Hybrid RAG)
{existing_code_section.strip() if existing_code_section.strip() else "_No existing code snippets retrieved from RAG._"}

---

## 📎 Reference Sources (Jira Attachments, Git Links, KB)
{reference_section.strip() if reference_section.strip() else "_No external reference sources retrieved._"}

---

## 🔄 QA Rejection Feedback (Rework Cycle)
{rework_section.strip() if rework_section.strip() else "_None (First-pass implementation)._"}

---

## 📜 Full Raw Prompt Sent to LLM
```text
{prompt}
```
"""
        run_filename = self._build_llm_context_filename(
            story_key=story_key,
            title=title,
            workflow_id=workflow_id,
            story_id=story_id,
            loop_iteration=loop_iteration,
        )
        from app.services.storage_service import StorageService
        save_res = StorageService.save_file(
            filename=run_filename,
            content=md_content.encode("utf-8"),
            subfolder="llm_context",
            keep_local_copy=True,
        )
        resolved_path = save_res.get("local_path") or save_res["location"]
        self.logger.info(f"[DeveloperAgent] Saved LLM context markdown via {save_res['provider']} to {save_res['location']}")
        return resolved_path

    def _save_prompt_to_scratch(self, *args, **kwargs) -> str:
        """Backward-compatible alias delegating to `_save_llm_context_markdown`."""
        kwargs.setdefault("system_instruction", "You are a senior software developer. Respond ONLY with valid JSON.")
        return self._save_llm_context_markdown(*args, **kwargs)

    def _execute(self, context: dict) -> AgentResult:
        story = context.get('story')
        impl_map = context.get('implementation_map', {})
        qa_feedback = context.get('qa_feedback')
        loop_iteration = context.get('loop_iteration', 1)

        if not story:
            return AgentResult(success=False, error="No story provided to DeveloperAgent.")

        title = story.title if hasattr(story, 'title') else story.get('title', '')
        description = story.description if hasattr(story, 'description') else story.get('description', '')
        acceptance_criteria = story.acceptance_criteria if hasattr(story, 'acceptance_criteria') else story.get('acceptance_criteria', '')

        rework_section = ""
        if qa_feedback:
            rework_section = REWORK_SECTION_TEMPLATE.format(
                iteration=loop_iteration,
                qa_feedback=qa_feedback
            )

        # ── RAG Query #2: Targeted Snippets for Files to Modify ──
        existing_code_section = ""
        try:
            from app.services.rag_service import RagService
            rag_service = RagService.get_instance()

            base_col_name = impl_map.get('base_collection')
            overlay_col_name = impl_map.get('overlay_collection')

            base_col = rag_service.get_collection(base_col_name) if base_col_name else None
            overlay_col = rag_service.get_collection(overlay_col_name) if overlay_col_name else None

            target_files = [f.get('file', '') for f in impl_map.get('files_to_modify', []) if f.get('file')]
            query_dev = f"Functions, routes, schemas, and models for: {' '.join(target_files)} {title} {acceptance_criteria}"
            if qa_feedback:
                query_dev += f"\nAddress QA Feedback: {qa_feedback}"

            snippets = rag_service.query_hybrid_rag(base_col, overlay_col, query_dev, n_results=6)
            if snippets:
                existing_code_section = "EXISTING REPOSITORY CODE CONTEXT (Hybrid RAG: Overlay > Base):\n"
                for s in snippets:
                    existing_code_section += f"\n--- FILE: {s['file_path']} (Lines {s['start_line']}-{s['end_line']}) [{s['source']}] ---\n{s['code']}\n"
                    
            # ── RAG Query #2.5: Reference Repositories ──
            reference_cols = impl_map.get('reference_collections', [])
            if reference_cols:
                existing_code_section += "\n\nREFERENCE REPOSITORY CONTEXT:\n"
                for ref_col_name in reference_cols:
                    try:
                        ref_col = rag_service.get_collection(ref_col_name)
                        ref_snippets = rag_service.query_hybrid_rag(ref_col, None, query_dev, n_results=3)
                        for s in ref_snippets:
                            existing_code_section += f"\n--- [REFERENCE REPO] FILE: {s['file_path']} (Lines {s['start_line']}-{s['end_line']}) ---\n{s['code']}\n"
                    except Exception as e:
                        self.logger.warning(f"[DeveloperAgent] Failed to query reference collection {ref_col_name}: {e}")

        except Exception as e:
            self.logger.warning(f"[DeveloperAgent] RAG Query #2 failed, using raw repo_files fallback: {e}")

        # Fallback to in-memory files if RAG retrieved nothing
        if not existing_code_section:
            repo_files = impl_map.get('repo_files', {})
            if repo_files:
                existing_code_section = "EXISTING REPOSITORY CODE CONTEXT:\n"
                for fpath, fcontent in repo_files.items():
                    if fpath.endswith(('.py', '.js', '.jsx', '.ts', '.tsx', '.html', '.json')) and len(fcontent) < 4000:
                        existing_code_section += f"\n--- FILE: {fpath} ---\n{fcontent}\n"

        # ── Read FULL current contents of target files from workspace disk ──
        # Prevents partial RAG snippets from causing accidental deletions during full_content rewrites.
        repo_dir_map = impl_map.get('repo_dir_map', {}) or context.get('repo_dir_map', {}) or {}
        primary_repo_dir = impl_map.get('repo_dir') or context.get('workspace_dir')
        full_target_sections = []
        total_full_chars = 0
        max_total_full_chars = 80000
        seen_target_keys = set()

        for mod_entry in impl_map.get('files_to_modify', []):
            if not isinstance(mod_entry, dict):
                continue
            rel_file = (mod_entry.get('file') or '').strip()
            t_repo = (mod_entry.get('target_repo') or '').strip()
            if not rel_file:
                continue
            dedup_key = (t_repo, rel_file)
            if dedup_key in seen_target_keys:
                continue
            seen_target_keys.add(dedup_key)

            resolved_dir = repo_dir_map.get(t_repo) if t_repo and t_repo in repo_dir_map else primary_repo_dir
            if not resolved_dir:
                continue
            abs_target = os.path.join(resolved_dir, rel_file.replace('/', os.sep))
            if not os.path.isfile(abs_target):
                continue
            try:
                with open(abs_target, 'r', encoding='utf-8', errors='replace') as fh:
                    file_text = fh.read()
                if len(file_text) > 25000:
                    file_text = file_text[:25000] + "\n... [TRUNCATED AT 25000 CHARS]"
                if total_full_chars + len(file_text) > max_total_full_chars:
                    break
                total_full_chars += len(file_text)
                repo_label = f"[{t_repo}] " if t_repo else ""
                full_target_sections.append(f"--- FULL FILE: {repo_label}{rel_file} ---\n{file_text}")
            except Exception as read_err:
                self.logger.warning(f"[DeveloperAgent] Could not read full target file {rel_file}: {read_err}")

        repo_contracts = impl_map.get('repo_contracts', '')
        if repo_contracts:
            existing_code_section = f"REPOSITORY TREE & API/EXPORT CONTRACTS:\n{repo_contracts}\n\n{existing_code_section}".strip()

        if full_target_sections:
            existing_code_section += (
                "\n\nFULL CURRENT TARGET FILES (READ DIRECTLY FROM WORKSPACE — PRESERVE ALL UNRELATED EXISTING CODE):\n"
                + "\n\n".join(full_target_sections)
            )

        # ── RAG Query for Reference Sources (Jira Attachments, Git Links, KB) ──
        reference_section = ""
        reference_collection_name = context.get('reference_collection')
        story_id_val = story.id if hasattr(story, 'id') else (story.get('id') if isinstance(story, dict) else None)
        if not reference_collection_name and story_id_val:
            reference_collection_name = f"story_refs_{story_id_val}"
        try:
            if reference_collection_name:
                from app.services.reference_source_service import ReferenceSourceService
                ref_query = f"{title} {acceptance_criteria} {description}"[:500]
                ref_results = ReferenceSourceService.query_references(
                    story_id=story_id_val or 0,
                    query=ref_query,
                    n_results=5
                )
                if ref_results:
                    reference_section = "\n## REFERENCE SOURCES (Jira Attachments, Git Links, Knowledge Base):\n"
                    for ref in ref_results:
                        src_type = ref.get('source_type', 'reference')
                        fname = ref.get('filename', '')
                        text = ref.get('text', '')
                        reference_section += f"\n--- [{src_type.upper()}] {fname} ---\n{text[:1500]}\n"
        except Exception as ref_err:
            self.logger.warning(f"[DeveloperAgent] Reference source query failed (non-fatal): {ref_err}")

        # Build repo names list for prompt
        repo_context_list = impl_map.get('repo_context_list', [])
        repo_dir_map = impl_map.get('repo_dir_map', {})
        if repo_context_list:
            repo_names_list = "\n".join(repo_context_list)
        elif repo_dir_map:
            repo_names_list = "\n".join([f"- {name}" for name in repo_dir_map.keys()])
        else:
            repo_names_list = "- primary-repo (single repository)"

        prompt = DEVELOPER_PROMPT_TEMPLATE.format(
            title=title,
            description=description,
            acceptance_criteria=acceptance_criteria,
            repo_names_list=repo_names_list,
            context_summary=impl_map.get('context_summary', 'No context available'),
            files_to_modify=str(impl_map.get('files_to_modify', [])),
            patterns_found=str(impl_map.get('patterns_found', [])),
            implementation_notes=impl_map.get('implementation_notes', ''),
            existing_code_section=existing_code_section,
            reference_section=reference_section,
            rework_section=rework_section
        )

        # ── 1. Save full prompt to DB (step_record.agent_prompt) ──
        step_record = context.get('step_record') or getattr(self, 'current_step', None)
        if step_record:
            try:
                step_record.agent_prompt = prompt
                self.db.session.commit()
                self.logger.info(f"[DeveloperAgent] Saved full LLM prompt to step #{step_record.id} in DB ({len(prompt)} chars)")
            except Exception as e:
                self.logger.warning(f"[DeveloperAgent] Failed to persist prompt to step_record in DB: {e}")

        system_instruction = "You are a senior software developer. Respond ONLY with valid JSON."

        def _persist_llm_context_md(token_usage: dict | None = None):
            try:
                self._save_llm_context_markdown(
                    context=context,
                    prompt=prompt,
                    system_instruction=system_instruction,
                    title=title,
                    description=description,
                    acceptance_criteria=acceptance_criteria,
                    repo_names_list=repo_names_list,
                    impl_map=impl_map,
                    existing_code_section=existing_code_section,
                    reference_section=reference_section,
                    rework_section=rework_section,
                    loop_iteration=loop_iteration,
                    token_usage=token_usage,
                )
            except Exception as ctx_err:
                self.logger.warning(f"[DeveloperAgent] Failed to save LLM context markdown: {ctx_err}")

        # ── 2. Save structured JSON context & raw prompt to backend/llm_context/ Markdown ──
        _persist_llm_context_md(token_usage=None)

        token_usage = None
        try:
            llm_response = LLMService.generate_response(
                prompt=prompt,
                system_instruction=system_instruction,
                agent_name="Developer",
                expect_json=True
            )
            token_usage = self._collect_llm_usage(prompt, llm_response, system_instruction)

            try:
                parsed = parse_llm_json(llm_response)
            except ValueError as parse_err:
                self.logger.warning(f"[DeveloperAgent] Initial JSON parse failed ({parse_err}); attempting 1-shot JSON repair...")
                repair_sys = "You are a strict JSON syntax repair tool. Respond ONLY with valid JSON."
                repair_prompt = (
                    "Fix the syntax of the following invalid JSON so that it is strictly valid JSON "
                    "matching the required schema (summary, pr_descriptions, changes, total_files_changed, ready_for_validation). "
                    "Do NOT remove or truncate any code in `full_content`. Respond ONLY with valid JSON:\n\n"
                    f"{llm_response}"
                )
                repaired_response = LLMService.generate_response(
                    prompt=repair_prompt,
                    system_instruction=repair_sys,
                    agent_name="Developer",
                    expect_json=True
                )
                token_usage = self._collect_llm_usage(
                    repair_prompt,
                    repaired_response,
                    repair_sys,
                    previous_usage=token_usage,
                )
                parsed = parse_llm_json(repaired_response)

            # Update top-of-file token counts in backend/llm_context/ with actual LLM usage
            _persist_llm_context_md(token_usage=token_usage)

            summary = parsed.get('summary', '')
            pr_descriptions = parsed.get('pr_descriptions', {})
            changes = parsed.get('changes', [])

            # Write changes to the correct repo directory (multi-repo routing)
            repo_dir_map = impl_map.get('repo_dir_map', {}) or context.get('repo_dir_map', {}) or {}
            primary_repo_dir = impl_map.get('repo_dir') or context.get('workspace_dir')
            dir_to_repo_name = {os.path.normpath(v): k for k, v in repo_dir_map.items() if v}
            preservation_warnings = []
            last_used_repo_dir = primary_repo_dir
            last_used_repo_name = next(iter(repo_dir_map.keys()), '') if repo_dir_map else ''

            for c in changes:
                rf = c.get('file')
                action = c.get('action', 'modify').lower()
                if not rf:
                    continue

                # Route to correct repo dir based on target_repo
                c_target_repo = c.get('target_repo', '')
                if c_target_repo and c_target_repo in repo_dir_map:
                    repo_dir = repo_dir_map[c_target_repo]
                else:
                    repo_dir = primary_repo_dir

                if not repo_dir or not os.path.exists(repo_dir):
                    self.logger.warning(f"[DeveloperAgent] repo_dir not found for change {rf} (target_repo={c_target_repo}), skipping write.")
                    continue

                last_used_repo_dir = repo_dir
                last_used_repo_name = c_target_repo or dir_to_repo_name.get(os.path.normpath(repo_dir), last_used_repo_name)

                full_p = os.path.join(repo_dir, rf)
                if action == 'delete':
                    if os.path.exists(full_p):
                        try:
                            os.remove(full_p)
                            self.logger.info(f"[DeveloperAgent] Deleted file per action: {rf}")
                        except Exception:
                            pass
                elif action in ('create', 'modify'):
                    cnt = c.get('full_content') or c.get('code_snippet')
                    if cnt:
                        if action == 'modify' and os.path.exists(full_p) and rf.endswith(('.py', '.js', '.jsx', '.ts', '.tsx')):
                            try:
                                with open(full_p, 'r', encoding='utf-8', errors='replace') as f_old:
                                    old_text = f_old.read()
                                if rf.endswith('.py'):
                                    old_defs = set(re.findall(r'(?:def|class)\s+([a-zA-Z0-9_]+)\s*[\(:]', old_text))
                                    new_defs = set(re.findall(r'(?:def|class)\s+([a-zA-Z0-9_]+)\s*[\(:]', cnt))
                                    missing_defs = sorted(old_defs - new_defs)
                                    if missing_defs:
                                        msg = f"Existing Python symbols {missing_defs} removed from '{rf}'"
                                        preservation_warnings.append(msg)
                                        self.logger.warning(f"[DeveloperAgent] Preservation Notice: {msg}")
                                else:
                                    old_exports = set(re.findall(r'export\s+(?:default\s+)?(?:async\s+)?(?:function|const|class)\s+([a-zA-Z0-9_]+)', old_text))
                                    new_exports = set(re.findall(r'export\s+(?:default\s+)?(?:async\s+)?(?:function|const|class)\s+([a-zA-Z0-9_]+)', cnt))
                                    missing_exports = sorted(old_exports - new_exports)
                                    if missing_exports:
                                        msg = f"Existing JS/TS exports {missing_exports} removed from '{rf}'"
                                        preservation_warnings.append(msg)
                                        self.logger.warning(f"[DeveloperAgent] Preservation Notice: {msg}")
                            except Exception as guard_err:
                                self.logger.warning(f"[DeveloperAgent] Preservation check warning: {guard_err}")

                        os.makedirs(os.path.dirname(full_p), exist_ok=True)
                        with open(full_p, 'w', encoding='utf-8') as f:
                            f.write(cnt)
            # ── README.md Fail-Safe ────────────────────────────────────────────
            # Guarantee that README.md is always updated, even if LLM omitted it
            readme_in_changes = any(
                'readme' in (c.get('file') or '').lower()
                for c in changes
            )
            if not readme_in_changes and last_used_repo_dir and os.path.exists(last_used_repo_dir):
                try:
                    changelog_entry = (
                        f"\n\n## Changelog & Recent Updates\n\n"
                        f"### {title}\n\n"
                        f"{description[:600] if description else 'No description provided.'}\n\n"
                        f"**Acceptance Criteria:**\n{acceptance_criteria[:400] if acceptance_criteria else 'N/A'}\n"
                    )
                    readme_path = os.path.join(last_used_repo_dir, 'README.md')
                    if os.path.exists(readme_path):
                        with open(readme_path, 'r', encoding='utf-8', errors='replace') as f_in:
                            existing_readme = f_in.read()
                    else:
                        existing_readme = f"# {title}\n"
                    new_readme = existing_readme.rstrip() + changelog_entry
                    with open(readme_path, 'w', encoding='utf-8') as f_out:
                        f_out.write(new_readme)
                    readme_change = {
                        "file": "README.md",
                        "action": "modify",
                        "description": f"Auto-generated changelog entry for: {title}",
                        "code_snippet": changelog_entry,
                        "full_content": new_readme,
                        "satisfies_criteria": ["README documentation updated"]
                    }
                    if last_used_repo_name:
                        readme_change["target_repo"] = last_used_repo_name
                    changes.append(readme_change)
                    self.logger.info(f"[DeveloperAgent] README.md auto-updated for story: {title}")
                except Exception as readme_err:
                    self.logger.warning(f"[DeveloperAgent] README.md update failed: {readme_err}")

            # Metric: pr_summary_matches_diff (semantic filename check)

            pr_summary_matches_diff = 0.0
            actual_files = [c.get('file') for c in changes if c.get('file')]
            if actual_files and summary:
                matches = sum(1 for f in actual_files if f in summary)
                pr_summary_matches_diff = float(matches) / len(actual_files)
                
                try:
                    from app.services.metrics_service import MetricsService
                    workflow_id = context.get('workflow_id')
                    story_id = story.id if hasattr(story, 'id') else (story.get('id') if isinstance(story, dict) else None)
                    if workflow_id and story_id:
                        MetricsService.record_metrics(
                            workflow_id=workflow_id,
                            story_id=story_id,
                            metrics={"pr_summary_matches_diff": pr_summary_matches_diff}
                        )
                except Exception as metric_err:
                    self.logger.error(f"Failed to record metric pr_summary_matches_diff: {metric_err}")

            return AgentResult(
                success=True,
                prompt=prompt,
                token_count=int(token_usage.get("total_tokens", 0)) if token_usage else 0,
                output={
                    "summary": summary,
                    "pr_descriptions": pr_descriptions,
                    "changes": changes,
                    "total_files_changed": parsed.get('total_files_changed', len(changes)),
                    "ready_for_validation": parsed.get('ready_for_validation', True),
                    "loop_iteration": loop_iteration,
                    "repo_dir": last_used_repo_dir,
                    "repo_dir_map": repo_dir_map,
                    "preservation_warnings": preservation_warnings
                }
            )

        except Exception as e:
            self.logger.error(f"DeveloperAgent code generation failed: {e}")
            return AgentResult(
                success=False,
                prompt=prompt if 'prompt' in locals() else None,
                error=f"DeveloperAgent failed to generate code for '{title}': {e}"
            )
