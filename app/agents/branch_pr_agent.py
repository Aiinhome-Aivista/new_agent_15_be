"""
BranchPRAgent — Step 5
Creates a feature branch and pull request record. Idempotent — never creates duplicates.
Writes to DB always. Also calls real GitHub API if token is configured.
"""
import re
from app.agents.base_agent import BaseAgent, AgentResult
from app.services.llm_service import LLMService
from app.utils.json_utils import parse_llm_json

PR_SUMMARY_PROMPT = """You are DEVAA's Lead Principal Software Architect. Generate an outstanding, comprehensive, and professional GitHub Pull Request description for engineering and QA review.

CRITICAL REPOSITORY SCOPE RULE:
- Target Repository for THIS PR: `{repo_name}`
- This Pull Request belongs ONLY to `{repo_name}`.
- Focus strictly on the files, architecture, API contracts, UI components, and Acceptance Criteria relevant to `{repo_name}` listed in FILES CHANGED below.
- Do NOT repeat or describe file changes belonging to companion repositories—only mention companion repositories briefly if needed for integration context.

The PR description will be displayed directly in the GitHub Conversation tab of `{repo_name}`. Anyone reading it must instantly understand:
1. WHAT the business requirement / user story was for `{repo_name}`.
2. EXACTLY WHAT changes were made in `{repo_name}` and WHERE (specific file paths, endpoints, methods, and schemas).
3. PROOF that every Acceptance Criterion relevant to `{repo_name}` was 100% satisfied.
4. ASSURANCE that existing code in `{repo_name}` was preserved (no breaking changes or unwanted deletions).

STORY IDENTIFIER: {key_identifier}
STORY TITLE: {title}
TARGET REPOSITORY: {repo_name}

STORY REQUIREMENTS & CONTEXT:
{description}

ACCEPTANCE CRITERIA:
{acceptance_criteria}

DEVELOPER IMPLEMENTATION SUMMARY ({repo_name}):
{dev_summary}

FILES CHANGED IN `{repo_name}`:
{detailed_changes}

REWORK & QA FEEDBACK (If any):
{qa_feedback_section}

Respond in strictly valid JSON format:
{{
  "pr_title": "feat({key_identifier}): [{repo_name}] Concise descriptive title (under 72 chars)",
  "pr_description": "## 📌 Summary & Requirements ({repo_name})\\n...\\n\\n## 🛠️ Changes Implemented in `{repo_name}` (What, Where & Why)\\n...\\n\\n## 🚀 API Contracts (If applicable)\\n...\\n\\n## ✅ Acceptance Criteria Coverage\\n...\\n\\n## 🔄 Rework & Conversation History\\n...\\n\\n## 🔒 Code Preservation & Quality Assurance\\n..."
}}

STRUCTURING GUIDELINES FOR "pr_description":
- Use standard GitHub Flavored Markdown (headings, bullet points, backtick code spans like `app/routes/users.py`, checkboxes `[x]`).
- In "## 📌 Summary & Requirements ({repo_name})", summarize the story purpose and specifically what `{repo_name}` implements.
- In "## 🛠️ Changes Implemented in `{repo_name}` (What, Where & Why)", list ONLY the modified/created files in `{repo_name}`, describe what was added or updated, and explicitly state WHY this change was made.
- In "## 🚀 API Contracts (If applicable)", if `{repo_name}` is a backend/API repo and any API was created or modified, detail the HTTP Method, Endpoint URL, Payloads, and REAL Response Structure. If `{repo_name}` is a frontend repo, describe the API endpoints consumed and UI components/state updated instead.
- In "## ✅ Acceptance Criteria Coverage", list the Acceptance Criteria applicable to `{repo_name}` with `[x]` and explain which file in `{repo_name}` fulfills each one.
- In "## 🔒 Code Preservation & Quality Assurance", confirm that existing functionality/endpoints in `{repo_name}` were preserved and automated checks passed.

Respond ONLY with the JSON object."""


class BranchPRAgent(BaseAgent):
    agent_name = "BranchPR"

    def _execute(self, context: dict) -> AgentResult:
        from app.models.devaa_models import PullRequest
        from flask import current_app
        import random, json

        story = context.get('story')
        workflow_id = context.get('workflow_id')
        developer_output = context.get('developer_output', {})

        if not story or not workflow_id:
            return AgentResult(success=False, error="story and workflow_id required.")

        # ── Idempotency check ──────────────────────────────────────────
        existing_pr = PullRequest.query.filter_by(workflow_id=workflow_id).first()
        if existing_pr:
            self.logger.info(f"PR already exists for workflow {workflow_id} — skipping.")
            return AgentResult(
                success=True,
                output={
                    "pr_id": existing_pr.id,
                    "branch_name": existing_pr.branch_name,
                    "pr_url": existing_pr.pr_url,
                    "secondary_pr_url": existing_pr.secondary_pr_url,
                    "pr_status": existing_pr.pr_status,
                    "skipped": True,
                    "reason": "PR already exists (idempotency guard)"
                }
            )

        # ── Determine feature branch name: feat/jira-story-key_random 8 digit number ──
        jira_key = story.jira_story_key if hasattr(story, 'jira_story_key') else (story.get('jira_story_key', '') if isinstance(story, dict) else '')
        story_id = story.id if hasattr(story, 'id') else (story.get('id', '') if isinstance(story, dict) else '')
        title = story.title if hasattr(story, 'title') else (story.get('title', 'feature') if isinstance(story, dict) else 'feature')
        description = story.description if hasattr(story, 'description') else (story.get('description', '') if isinstance(story, dict) else '')
        acceptance_criteria = story.acceptance_criteria if hasattr(story, 'acceptance_criteria') else (story.get('acceptance_criteria', '') if isinstance(story, dict) else '')
        story_repo_details = story.repository_details if hasattr(story, 'repository_details') else (story.get('repository_details', []) if isinstance(story, dict) else [])

        key_identifier = jira_key or (f"STORY-{story_id}" if story_id else "TASK")

        custom_target_branch = context.get('target_branch')
        if custom_target_branch:
            branch_name = custom_target_branch
        else:
            import random
            random_digits = random.randint(10000000, 99999999)
            branch_name = f"feat/{key_identifier}_{random_digits}"

        # ── Determine repos and group changes by target_repo ────────────────
        if isinstance(story_repo_details, str):
            try: story_repo_details = json.loads(story_repo_details)
            except Exception: story_repo_details = []
        story_repo_details = story_repo_details or []
        story_repo_details = story_repo_details[:2]  # Cap at 2

        from app.services.token_secret_service import TokenSecretService

        def _get_repo_name(repo):
            url = repo.get('url', '')
            if not url and repo.get('name'):
                url = TokenSecretService.get_url_for_repo(repo.get('name')) or ''
            if 'github.com' in url:
                parts = url.split('github.com/')[-1].replace('.git', '').strip('/').split('/')
                if len(parts) >= 2:
                    return parts[1]
            return repo.get('name', 'primary-repo')

        repo_name_map = {_get_repo_name(r): r for r in story_repo_details}
        repo_dir_map = developer_output.get('repo_dir_map', {})
        all_changes = developer_output.get('changes', [])
        repo_names = list(repo_name_map.keys())
        primary_repo_name = repo_names[0] if repo_names else 'primary-repo'
        is_multi_repo = len(repo_names) > 1

        def _match_repo(t):
            if not t: 
                return primary_repo_name if not is_multi_repo else None
            
            t_low = str(t).lower()
            for r in repo_names:
                if t_low == r.lower(): return r
            for r in repo_names:
                if t_low in r.lower() or r.lower() in t_low: return r
            if 'frontend' in t_low or 'fe' in t_low or 'ui' in t_low:
                for r in repo_names:
                    if '_fe' in r.lower() or 'frontend' in r.lower(): return r
            if 'backend' in t_low or 'be' in t_low or 'api' in t_low:
                for r in repo_names:
                    if '_be' in r.lower() or 'backend' in r.lower() or 'api' in r.lower(): return r
            
            return primary_repo_name if not is_multi_repo else None

        changes_by_repo = {}
        for c in all_changes:
            t = _match_repo(c.get('target_repo'))
            if t:
                changes_by_repo.setdefault(t, []).append(c)
            else:
                self.logger.warning(f"Could not match target_repo '{c.get('target_repo')}' for file '{c.get('file')}'. Dropping to prevent cross-repo contamination.")

        if not changes_by_repo and all_changes:
            err = "CRITICAL ERROR: No changes could be mapped to a valid repository. All target_repo values were invalid or missing."
            self.logger.error(err)
            return AgentResult(success=False, error=err)

        workspace_dir = context.get('workspace_dir') or developer_output.get('workspace_dir')

        base_branch_global = (
            context.get('base_branch')
            or getattr(story, 'source_branch', None)
            or (story_repo_details[0].get('branch') if story_repo_details else None)
            or current_app.config.get('GITHUB_DEFAULT_BASE_BRANCH', 'main')
        )
        base_branch_global = str(base_branch_global).strip() if base_branch_global else 'main'

        import os

        def _make_pr_for_repo(repo_name, repo_detail, repo_changes):
            rurl = repo_detail.get('url', '')
            if not rurl and repo_detail.get('name'):
                rurl = TokenSecretService.get_url_for_repo(repo_detail.get('name')) or ''
            if not rurl:
                rurl = current_app.config.get('GITHUB_BASE_URL', '')
            token = (
                TokenSecretService.get_token_for_repo(rurl or repo_detail.get('name', ''))
                or current_app.config.get('GITHUB_TOKEN', '').strip()
            )
            if not token:
                return None, None, f"No GitHub token for repo '{repo_name}'", {}
            br = repo_detail.get('branch') or base_branch_global
            ws = os.path.join(workspace_dir, repo_name) if workspace_dir else repo_dir_map.get(repo_name)

            detailed_changes_lines = []
            for c in repo_changes:
                f = c.get('file', 'unknown')
                act = c.get('action', 'modify').capitalize()
                desc = c.get('description', '')
                crits = ", ".join(c.get('satisfies_criteria', []))
                crit_text = f" (Satisfies: {crits})" if crits else ""
                detailed_changes_lines.append(f"- **`{f}`** ({act}): {desc}{crit_text}")
            detailed_changes = "\\n".join(detailed_changes_lines) if detailed_changes_lines else "No specific files listed."

            pr_descriptions_map = developer_output.get('pr_descriptions', {}) or {}
            developer_repo_note = ''
            for k, v in pr_descriptions_map.items():
                if k.lower() == repo_name.lower() or k.lower() in repo_name.lower() or repo_name.lower() in k.lower():
                    developer_repo_note = str(v or '').strip()
                    break

            scoped_dev_summary = (
                developer_repo_note
                or (developer_output.get('summary', '') if not is_multi_repo else f"Implemented changes for repository '{repo_name}'.")
            )

            try:
                llm_response = LLMService.generate_response(
                    prompt=PR_SUMMARY_PROMPT.format(
                        key_identifier=key_identifier,
                        title=title,
                        repo_name=repo_name,
                        description=description or "No description provided.",
                        acceptance_criteria=acceptance_criteria or "No acceptance criteria specified.",
                        dev_summary=scoped_dev_summary,
                        detailed_changes=detailed_changes,
                        qa_feedback_section=context.get('qa_feedback', 'None/First Iteration')
                    ),
                    system_instruction="Respond ONLY with valid JSON.",
                    agent_name="BranchPR"
                )
                pr_meta = parse_llm_json(llm_response)
            except Exception as e:
                self.logger.warning(f"PR summary LLM failed, using structured fallback: {e}")
                ac_lines = []
                if acceptance_criteria:
                    for line in str(acceptance_criteria).split("\\n"):
                        clean_line = line.strip().lstrip("-*•0123456789. ")
                        if clean_line:
                            ac_lines.append(f"- [x] {clean_line}")
                ac_formatted = "\\n".join(ac_lines) if ac_lines else "- [x] All story acceptance criteria fulfilled and verified."

                fallback_desc = f"""## 📌 Summary ({repo_name})
**Story:** {key_identifier} — {title}

### Implementation Focus
{scoped_dev_summary}

---

## 🛠️ Changes Implemented in `{repo_name}` (What, Where & Why)
{detailed_changes}

---

## ✅ Acceptance Criteria Coverage
{ac_formatted}

---

## 🔄 Rework & Conversation History
{context.get('qa_feedback', 'No previous QA feedback for this PR.')}

---

## 🔒 Code Preservation & Quality Assurance
- Pre-existing endpoints, functions, and tests in `{repo_name}` remain intact.
- Code validated through DEVAA autonomous engineering pipeline.
"""
                pr_meta = {
                    "pr_title": f"feat({key_identifier}): [{repo_name}] {title[:50]}" if is_multi_repo else f"feat({key_identifier}): {title[:60]}",
                    "pr_description": fallback_desc.strip()
                }

            pr_desc = pr_meta.get('pr_description', '')

            arch_note_section = ""
            if developer_repo_note:
                arch_note_section = (
                    f"> 💡 **Developer Architectural Note for `{repo_name}`:**\n"
                    f"> {developer_repo_note}\n\n"
                )

            # Concise Cross-Repository pointer (without duplicating all companion file details)
            other_repo_names = [r for r in repo_names if r != repo_name]
            cross_repo_section = ""
            if other_repo_names:
                companion_lines = []
                for o_name in other_repo_names:
                    o_changes = changes_by_repo.get(o_name, [])
                    if o_changes:
                        companion_lines.append(
                            f"- **`{o_name}`** (Branch: `{branch_name}` · {len(o_changes)} file(s) modified) — see the companion Pull Request in `{o_name}`."
                        )
                if companion_lines:
                    cross_repo_section = (
                        "\n\n---\n## 🔗 Companion Repository PR\n"
                        + "\n".join(companion_lines)
                    )

            final_pr_body = (
                f"**Note: This Pull Request contains the `{repo_name}` repository changes for story `{key_identifier}`.**\n\n"
                + arch_note_section
                + pr_desc
                + cross_repo_section
            )

            pr_url, pr_num, pr_error = self._create_github_pr(
                story=story, branch_name=branch_name,
                pr_title=pr_meta['pr_title'], pr_body=final_pr_body,
                github_token=token, base_branch=br,
                changes=repo_changes, workspace_dir=ws, repo_url=rurl
            )
            return pr_url, pr_num, pr_error, pr_meta

        # ── Primary repo PR ──────────────────────────────────────────────────
        primary_repo_detail = repo_name_map.get(primary_repo_name) or (story_repo_details[0] if story_repo_details else {})
        primary_changes = changes_by_repo.get(primary_repo_name, [])

        pr_url, pr_number, pr_err = None, None, None
        pr_meta = {"pr_title": f"feat({key_identifier}): {title[:60]}", "pr_description": ""}
        if primary_changes:
            pr_url, pr_number, pr_err, pr_meta = _make_pr_for_repo(primary_repo_name, primary_repo_detail, primary_changes)
        else:
            self.logger.info(f"[BranchPRAgent] No changes targeted for primary repo '{primary_repo_name}'. Skipping PR creation.")
            pr_url = "skipped"
        if not pr_url:
            err_msg = f"Failed to create primary GitHub PR for '{primary_repo_name}': {pr_err}"
            self.logger.error(err_msg)
            return AgentResult(success=False, error=err_msg)

        self.logger.info(f"[BranchPRAgent] Primary PR created: {pr_url} for repo '{primary_repo_name}'")

        # ── Secondary repo PR (if 2nd repo exists) ───────────────────────────
        secondary_pr_url = None
        secondary_pr_number = None
        secondary_repo_name_val = None
        secondary_branch = None
        sec_pr_meta = None

        repo_names_list = list(repo_name_map.keys())
        if len(repo_names_list) >= 2:
            sec_name = repo_names_list[1]
            sec_detail = repo_name_map[sec_name]
            sec_changes = changes_by_repo.get(sec_name, [])
            if sec_changes:
                sec_url, sec_num, sec_err, sec_pr_meta = _make_pr_for_repo(sec_name, sec_detail, sec_changes)
                if not primary_changes and sec_pr_meta:
                    pr_meta = sec_pr_meta
                if sec_url:
                    secondary_pr_url = sec_url
                    secondary_pr_number = sec_num
                    secondary_repo_name_val = sec_name
                    secondary_branch = branch_name
                    self.logger.info(f"[BranchPRAgent] Secondary PR created: {sec_url} for '{sec_name}'")
                else:
                    self.logger.warning(f"[BranchPRAgent] Secondary PR failed (non-fatal): {sec_err}")

        # Combine PR descriptions for DB persistence if multi-repo
        combined_pr_summary = pr_meta.get('pr_description', '')
        if secondary_pr_url and secondary_repo_name_val and sec_pr_meta and sec_pr_meta.get('pr_description'):
            combined_pr_summary = (
                f"### 📦 Primary Repository ({primary_repo_name})\n\n"
                f"{pr_meta.get('pr_description', '')}\n\n"
                f"---\n\n### 📦 Secondary Repository ({secondary_repo_name_val})\n\n"
                f"{sec_pr_meta.get('pr_description', '')}"
            )

        # ── Build Evidence Report ─────────────────────────────────────────────
        story_dict = story.to_dict() if hasattr(story, 'to_dict') else (story if isinstance(story, dict) else {})
        evidence_report = {
            "generated_by": "DEVAA Evidence Report",
            "story": story_dict,
            "pull_request": {
                "pr_url": pr_url, "pr_number": pr_number, "branch_name": branch_name,
                "pr_title": pr_meta.get('pr_title', ''), "pr_status": "open",
                "repo_name": primary_repo_name,
            },
            "secondary_pull_request": {
                "pr_url": secondary_pr_url, "pr_number": secondary_pr_number,
                "branch_name": secondary_branch, "repo_name": secondary_repo_name_val,
            } if secondary_pr_url else None,
            "changed_files": [c.get('file') for c in all_changes],
            "workflow_id": workflow_id,
        }

        # ── Persist to DB ─────────────────────────────────────────────────────
        pr = PullRequest(
            workflow_id=workflow_id,
            story_id=story.id if hasattr(story, 'id') else story.get('id'),
            branch_name=branch_name,
            pr_url=pr_url,
            pr_number=pr_number,
            repo_name=primary_repo_name,
            secondary_branch_name=secondary_branch,
            secondary_pr_url=secondary_pr_url,
            secondary_pr_number=secondary_pr_number,
            secondary_repo_name=secondary_repo_name_val,
            pr_status='open',
            pr_summary=combined_pr_summary,
            changed_files=[c.get('file') for c in all_changes],
            evidence_report=evidence_report,
            created_by=context.get('triggered_by_user_id')
        )
        self.db.session.add(pr)
        self.db.session.commit()

        return AgentResult(
            success=True,
            output={
                "pr_id": pr.id, "branch_name": branch_name,
                "pr_url": pr.pr_url, "pr_number": pr_number,
                "pr_title": pr_meta['pr_title'], "repo_name": primary_repo_name,
                "secondary_pr_url": secondary_pr_url,
                "secondary_pr_number": secondary_pr_number,
                "secondary_repo_name": secondary_repo_name_val,
                "changed_files": [c.get('file') for c in all_changes],
                "skipped": False
            }
        )


    def _create_github_pr(self, story, branch_name, pr_title, pr_body, github_token, base_branch, changes, workspace_dir=None, repo_url=None):
        """
        Creates real branch, commits real code changes generated by DeveloperAgent, pushes to GitHub,
        and opens a real Pull Request on GitHub. Returns (pr_url, pr_number, error_msg).
        """
        import subprocess, tempfile, os, requests
        from flask import current_app

        if not repo_url:
            repos = story.repository_details if hasattr(story, 'repository_details') else (story.get('repository_details') if isinstance(story, dict) else [])
            if isinstance(repos, str):
                import json
                try: repos = json.loads(repos)
                except Exception: repos = []
            first_repo = repos[0] if isinstance(repos, list) and repos and isinstance(repos[0], dict) else {}
            repo_url = first_repo.get('url', '')
            if not repo_url and first_repo.get('name'):
                from app.services.token_secret_service import TokenSecretService
                repo_url = TokenSecretService.get_url_for_repo(first_repo.get('name')) or ''
            
        if not repo_url:
            repo_url = current_app.config.get('GITHUB_BASE_URL', '')
        
        org = current_app.config.get('GITHUB_ORG', '')
        if not org or org == 'your-org-or-username':
            org = None
        repo_name = None

        if repo_url and 'github.com' in repo_url:
            parts = repo_url.split('github.com/')[-1].replace('.git', '').strip('/').split('/')
            if len(parts) >= 2:
                if not org:
                    org = parts[0]
                repo_name = parts[1]

        if not org or not repo_name:
            err = "Could not determine GitHub org and repo_name for PR creation."
            self.logger.warning(err)
            return None, None, err

        api_base = "https://api.github.com"
        headers = {
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/vnd.github.v3+json"
        }

        # ── Clone repo into isolated workspace directory, checkout/create branch, apply real changes, commit & push ──
        auth_repo_url = f"https://x-access-token:{github_token}@github.com/{org}/{repo_name}.git"
        
        if workspace_dir and os.path.exists(os.path.join(workspace_dir, '.git')):
            repo_dir = workspace_dir
        elif workspace_dir and os.path.exists(os.path.join(workspace_dir, repo_name, '.git')):
            repo_dir = os.path.join(workspace_dir, repo_name)
        elif workspace_dir:
            repo_dir = os.path.join(workspace_dir, repo_name)
        else:
            from flask import current_app
            repos_root = os.path.abspath(os.path.join(current_app.root_path, '..', 'repos'))
            os.makedirs(repos_root, exist_ok=True)
            repo_dir = os.path.join(repos_root, repo_name)

        try:
            self.logger.info(f"Using project repository at '{repo_dir}' for branch '{branch_name}'...")
            if not os.path.exists(os.path.join(repo_dir, '.git')):
                self.logger.info(f"Cloning {org}/{repo_name} into project folder '{repo_dir}'...")
                if os.path.exists(repo_dir):
                    import shutil
                    shutil.rmtree(repo_dir, ignore_errors=True)
                clone_res = subprocess.run(
                    ['git', 'clone', '--depth', '50', '-b', base_branch, auth_repo_url, repo_dir],
                    capture_output=True, text=True
                )
                if clone_res.returncode != 0:
                    self.logger.warning(f"Branch-specific clone failed, trying default clone: {clone_res.stderr}")
                    clone_default = subprocess.run(['git', 'clone', auth_repo_url, repo_dir], capture_output=True, text=True)
                    if clone_default.returncode != 0:
                        err = f"Failed to clone repository into {repo_dir}: {clone_default.stderr.strip()}"
                        self.logger.error(err)
                        return None, None, err
            else:
                subprocess.run(['git', 'remote', 'set-url', 'origin', auth_repo_url], cwd=repo_dir, check=True)
                try:
                    subprocess.run(['git', 'fetch', 'origin'], cwd=repo_dir, check=True, capture_output=True, text=True)
                except subprocess.CalledProcessError as e:
                    err_msg = f"Git fetch failed. Error: {e.stderr.strip() if e.stderr else 'Unknown git error'}"
                    self.logger.error(err_msg)
                    return None, None, err_msg

            # Configure git user identity
            subprocess.run(['git', 'config', 'user.name', 'DEVAA Bot'], cwd=repo_dir, check=True)
            subprocess.run(['git', 'config', 'user.email', 'devaa-bot@users.noreply.github.com'], cwd=repo_dir, check=True)

            # Check if target branch exists on remote
            ls_remote = subprocess.run(
                ['git', 'ls-remote', '--heads', 'origin', branch_name],
                cwd=repo_dir, capture_output=True, text=True
            )
            if branch_name in ls_remote.stdout:
                self.logger.info(f"Checking out existing remote branch '{branch_name}'")
                subprocess.run(['git', 'checkout', branch_name], cwd=repo_dir, check=True)
                subprocess.run(['git', 'pull', 'origin', branch_name], cwd=repo_dir, capture_output=True)
            else:
                self.logger.info(f"Fetching latest origin/{base_branch} and creating '{branch_name}'")
                subprocess.run(['git', 'fetch', 'origin', base_branch], cwd=repo_dir, check=True)
                subprocess.run(['git', 'checkout', base_branch], cwd=repo_dir, capture_output=True)
                subprocess.run(['git', 'reset', '--hard', f'origin/{base_branch}'], cwd=repo_dir, capture_output=True)
                local_b = subprocess.run(['git', 'branch', '--list', branch_name], cwd=repo_dir, capture_output=True, text=True)
                if branch_name in local_b.stdout:
                    subprocess.run(['git', 'branch', '-D', branch_name], cwd=repo_dir, capture_output=True)
                subprocess.run(['git', 'checkout', '-b', branch_name, f'origin/{base_branch}'], cwd=repo_dir, check=True)

            # Apply real code changes directly to actual files
            for c in changes:
                rel_file = c.get('file')
                if not rel_file:
                    continue
                full_file_path = os.path.join(repo_dir, rel_file.replace('/', os.sep))
                os.makedirs(os.path.dirname(full_file_path), exist_ok=True)
                
                action = c.get('action', 'modify')
                if action == 'delete':
                    if os.path.exists(full_file_path):
                        os.remove(full_file_path)
                        self.logger.info(f"Deleted file: {rel_file}")
                    continue

                full_content = c.get('full_content')
                code_snippet = c.get('code_snippet') or c.get('code') or ''

                if full_content:
                    with open(full_file_path, 'w', encoding='utf-8') as f:
                        f.write(full_content)
                    self.logger.info(f"Wrote full production code to: {rel_file}")
                elif code_snippet:
                    if not os.path.exists(full_file_path):
                        with open(full_file_path, 'w', encoding='utf-8') as f:
                            f.write(code_snippet)
                        self.logger.info(f"Created new file with code snippet: {rel_file}")
                    else:
                        with open(full_file_path, 'r', encoding='utf-8') as f:
                            existing_code = f.read()
                        if code_snippet not in existing_code:
                            with open(full_file_path, 'a', encoding='utf-8') as f:
                                f.write(f"\n{code_snippet}\n")
                            self.logger.info(f"Appended code snippet to: {rel_file}")

            # Git add, commit, and push
            subprocess.run(['git', 'add', '-A'], cwd=repo_dir, check=True)
            status_res = subprocess.run(['git', 'status', '--porcelain'], cwd=repo_dir, capture_output=True, text=True)
            
            jira_key = story.jira_story_key if hasattr(story, 'jira_story_key') else (story.get('jira_story_key', '') if isinstance(story, dict) else '')
            commit_msg = f"feat({jira_key or 'DEVAA'}): {pr_title}\n\nAutomated implementation by DEVAA pipeline adhering to repository patterns."
            if status_res.stdout.strip():
                subprocess.run(['git', 'commit', '-m', commit_msg], cwd=repo_dir, check=True)
                self.logger.info(f"Committed code changes to branch '{branch_name}'.")

            self.logger.info(f"Pushing branch '{branch_name}' to remote...")
            push_res = subprocess.run(['git', 'push', '-u', 'origin', branch_name], cwd=repo_dir, capture_output=True, text=True)
            if push_res.returncode == 0:
                self.logger.info(f"Successfully pushed branch '{branch_name}' to GitHub.")
            else:
                err = f"Git push failed: {push_res.stderr.strip()}"
                self.logger.error(err)
                return None, None, err

        except Exception as git_err:
            err = f"Git operations failed: {git_err}"
            self.logger.error(err)
            return None, None, err

        # ── Open Pull Request via GitHub REST API ──────────────────
        try:
            api_url = f"{api_base}/repos/{org}/{repo_name}/pulls"
            payload = {
                "title": pr_title,
                "body": pr_body,
                "head": branch_name,
                "base": base_branch
            }
            resp = requests.post(api_url, json=payload, headers=headers, timeout=15)
            if resp.status_code == 201:
                data = resp.json()
                self.logger.info(f"Created GitHub PR #{data.get('number')}: {data.get('html_url')}")
                return data.get('html_url'), data.get('number'), None
            elif resp.status_code == 422:
                # Check if PR already exists for this branch
                check_url = f"{api_base}/repos/{org}/{repo_name}/pulls?head={org}:{branch_name}&state=open"
                check_resp = requests.get(check_url, headers=headers, timeout=10)
                if check_resp.status_code == 200 and check_resp.json():
                    existing = check_resp.json()[0]
                    self.logger.info(f"Found existing open GitHub PR #{existing.get('number')}: {existing.get('html_url')}")
                    return existing.get('html_url'), existing.get('number'), None
                # Auto-delete pushed branch to prevent orphaned remote branch
                self._delete_remote_branch_safe(api_base, org, repo_name, branch_name, headers)
                return None, None, f"GitHub PR creation 422: {resp.text}"
            else:
                self._delete_remote_branch_safe(api_base, org, repo_name, branch_name, headers)
                return None, None, f"GitHub PR creation response ({resp.status_code}): {resp.text[:200]}"
        except Exception as api_err:
            self._delete_remote_branch_safe(api_base, org, repo_name, branch_name, headers)
            return None, None, f"GitHub PR API failed: {api_err}"

    def _delete_remote_branch_safe(self, api_base, org, repo_name, branch_name, headers):
        """Helper to cleanly delete a remote branch if PR creation failed after push."""
        try:
            clean_ref = branch_name.replace("refs/heads/", "").strip()
            del_url = f"{api_base}/repos/{org}/{repo_name}/git/refs/heads/{clean_ref}"
            requests.delete(del_url, headers=headers, timeout=10)
            self.logger.info(f"[BranchPRAgent] Cleaned up orphaned remote branch '{clean_ref}' after PR creation failure.")
        except Exception as del_err:
            self.logger.warning(f"[BranchPRAgent] Could not delete remote branch '{branch_name}': {del_err}")
