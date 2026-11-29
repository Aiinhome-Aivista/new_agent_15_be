"""
Orchestrator — Central state machine for DEVAA.
Runs all 8 agents in sequence:
  [ReworkHandler?] → Intake → RepoAnalysis → [Developer ↔ Validator loop] → BranchPR → Evidence → Comment

Persists a WorkflowStep for each agent execution.
Enforces loop limit via AGENT_MAX_LOOP_ITERATIONS.
"""
import os
import logging
from flask import current_app
from app import db
from app.models.workflow import Workflow, WorkflowStep
from app.models.story import Story
from app.models.devaa_models import SuccessMetric
from app.config.settings import Config
from app.services.rag_service import RagService

from app.agents.intake_validation_agent import IntakeValidationAgent
from app.agents.repo_analysis_agent import RepoAnalysisAgent
from app.agents.developer_agent import DeveloperAgent
from app.agents.validator_agent import ValidatorAgent
from app.agents.branch_pr_agent import BranchPRAgent
from app.agents.comment_agent import CommentAgent
from app.agents.rework_handler import ReworkHandler
from app.utils.pipeline_logger import log_event

logger = logging.getLogger(__name__)


class Orchestrator:

    def __init__(self):
        self.config = current_app.config
        self.max_loops = self.config.get('AGENT_MAX_LOOP_ITERATIONS', 3)

    def _make_step(self, workflow_id: int, step_type: str, prompt: str = None, iteration: int = 1) -> WorkflowStep:
        """Create and persist a WorkflowStep record in 'In Progress' state."""
        step = WorkflowStep(
            workflow_id=workflow_id,
            step_type=step_type,
            agent_prompt=prompt or '',
            status='In Progress',
            loop_iteration=iteration
        )
        db.session.add(step)
        db.session.commit()
        return step

    def _update_workflow_status(self, workflow: Workflow, status: str, current_agent: str = None):
        workflow.status = status
        if current_agent:
            workflow.current_agent = current_agent
        db.session.commit()

    def _record_metric(self, workflow_id, story_id, name, value, notes=None):
        try:
            metric = SuccessMetric(
                workflow_id=workflow_id,
                story_id=story_id,
                metric_name=name,
                metric_value=value,
                notes=notes
            )
            db.session.add(metric)
            db.session.commit()
        except Exception as e:
            logger.warning(f"Metric recording failed: {e}")

    def _handle_pipeline_failure(self, workflow, story, context_story, config,
                                  workflow_id, story_id, failed_stage, error_msg,
                                  workspace_dir=None, target_branch=None):
        """
        Central failure handler: executes 4-layer zero-dirty-state rollback via CleanupService,
        sanitizing remote Git/GitHub, ChromaDB overlays, Relational DB, and local workspaces,
        reverts story status to TO-DO, posts Jira comment, and logs failure.
        """
        try:
            from app.services.cleanup_service import CleanupService
            CleanupService.rollback_pipeline_run(
                workflow_id=workflow_id,
                story_id=story_id,
                failed_stage=failed_stage,
                error_msg=error_msg,
                workspace_dir=workspace_dir,
                target_branch=target_branch,
                context_story=context_story
            )
        except Exception as cleanup_err:
            logger.exception(f"[Orchestrator] Error during automated 4-layer rollback: {cleanup_err}")
            # Direct database fallback if cleanup service threw unexpected error
            if story and hasattr(story, 'status'):
                story.status = 'TO-DO'
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
            if workflow:
                workflow.status = 'Failed'
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()

            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Orchestrator', level='error',
                      message=f'💥 Pipeline FAILED at `{failed_stage}` — story reverted to TO-DO',
                      detail=str(error_msg)[:300] if error_msg else '')

    def run(self, workflow_id: int, triggered_by_user_id: int = None) -> dict:
        """
        Main orchestration entry point.
        Returns a result dict with final status and per-step results.
        """
        workflow = Workflow.query.get(workflow_id)
        if not workflow:
            return {"success": False, "error": f"Workflow {workflow_id} not found."}

        story = Story.query.get(workflow.story_id) if workflow.story_id else None
        if not story:
            logger.warning(f"No story linked to workflow {workflow_id}. Running in standalone mode.")

        config = self.config
        results = {}
        story_id = story.id if story else None

        self._update_workflow_status(workflow, 'Running', 'Intake')
        logger.info(f"[Orchestrator] Starting workflow {workflow_id} (type={workflow.workflow_type})")

        # ── Live Pipeline Log: kick-off ───────────────────────────
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='Orchestrator', level='info',
                  message='🚀 DEVAA Pipeline started',
                  detail=f'workflow_id={workflow_id}, type={workflow.workflow_type}')

        context_story = story or {
            'title': workflow.title,
            'description': workflow.requirements_doc,
            'acceptance_criteria': '', 'source_branch': '', 'repository_details': []
        }

        # ═══════════════════════════════════════════════════════════
        # CHANGE A — REWORK DETECTION via workflow_type field
        # Replaces fragile [REWORK] title-string detection
        # ═══════════════════════════════════════════════════════════
        is_rework = (workflow.workflow_type == 'rework')
        qa_feedback = None  # Carries human QA rejection text across agents

        if is_rework:
            logger.info(f"[Orchestrator] Rework workflow detected — loading QA feedback.")
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='ReworkHandler', level='info',
                      message='🔄 Rework detected — loading QA rejection feedback')
            self._update_workflow_status(workflow, 'Running', 'ReworkHandler')
            rework_step = self._make_step(
                workflow_id, 'ReworkHandler',
                'Load QA rejection feedback for rework run.'
            )
            rework_result = ReworkHandler(db=db, config=config).run(
                {'story': context_story, 'workflow_id': workflow_id},
                workflow_id=workflow_id, step_record=rework_step
            )
            if rework_result.success:
                qa_feedback = rework_result.output.get('qa_feedback', '')
                log_event(story_id=story_id or 0, workflow_id=workflow_id,
                          agent='ReworkHandler', level='success',
                          message=f'✅ QA feedback loaded ({len(qa_feedback)} chars)',
                          detail=qa_feedback)
                logger.info(
                    f"[Orchestrator] Rework QA feedback loaded: {len(qa_feedback)} chars"
                )
            else:
                log_event(story_id=story_id or 0, workflow_id=workflow_id,
                          agent='ReworkHandler', level='warning',
                          message=f'⚠️ ReworkHandler failed: {rework_result.error}')
                logger.warning(
                    f"[Orchestrator] ReworkHandler failed: {rework_result.error}. "
                    f"Continuing without QA feedback."
                )

        # ═══════════════════════════════════════════════════════════
        # STEP 1 — INTAKE VALIDATION
        # ═══════════════════════════════════════════════════════════
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='Intake', level='info',
                  message='📋 Intake Validation started — checking story completeness')
        self._update_workflow_status(workflow, 'Running', 'Intake')
        step1 = self._make_step(workflow_id, 'Intake', 'Validate story fields and completeness.')
        intake_agent = IntakeValidationAgent(db=db, config=config)

        intake_result = intake_agent.run(
            {'story': context_story},
            workflow_id=workflow_id, step_record=step1
        )
        results['intake'] = intake_result.output

        if not intake_result.success:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Intake', level='error',
                      message=f'❌ Intake Validation FAILED: {intake_result.error}')
            # Validation failed — story stays TO-DO
            step_c = self._make_step(workflow_id, 'Comment', 'Post validation failure comment.')
            CommentAgent(db=db, config=config).run({
                'story': context_story,
                'comment_type': 'validation_failure',
                'new_status': 'INVALID',
                'workflow_id': workflow_id,
                'extra': {'details': intake_result.error or 'Fields missing.'}
            }, workflow_id=workflow_id, step_record=step_c)

            self._update_workflow_status(workflow, 'Failed', 'Intake')
            self._record_metric(workflow_id, story_id, 'eligibility_accuracy', 0.0, 'Intake validation failed')
            return {"success": False, "stage": "intake", "error": intake_result.error, "results": results}

        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='Intake', level='success',
                  message='✅ Intake Validation passed — all required fields present')
        self._record_metric(workflow_id, story_id, 'eligibility_accuracy', 1.0, 'Intake validation passed')

        # ═══════════════════════════════════════════════════════════
        # CHANGE B — Step: Comment (ready_for_dev) & Jira transition to IN PROGRESS
        # Fires immediately after intake passes — before RepoAnalysis
        # ═══════════════════════════════════════════════════════════
        jira_key = getattr(story, 'jira_story_key', None) if story else (context_story.get('jira_story_key') if isinstance(context_story, dict) else None)
        in_progress_status = config.get('JIRA_STATUS_IN_PROGRESS', 'In Progress')

        # Determine feature branch name (feat/jira-story-key_random 8 digit number) and base branch
        import random
        base_branch = config.get('GITHUB_DEFAULT_BASE_BRANCH', 'main')
        repo_details = getattr(story, 'repository_details', None) if story else (context_story.get('repository_details') if isinstance(context_story, dict) else None)
        story_source_branch = getattr(story, 'source_branch', None) if story else (context_story.get('source_branch') if isinstance(context_story, dict) else None)
        if story_source_branch:
            base_branch = str(story_source_branch).strip()
        elif repo_details and isinstance(repo_details, list) and len(repo_details) > 0 and isinstance(repo_details[0], dict):
            base_branch = repo_details[0].get('branch') or repo_details[0].get('target_branch') or base_branch

        key_identifier = jira_key or (f"STORY-{story_id}" if story_id else "TASK")
        random_digits = random.randint(10000000, 99999999)
        target_branch = f"feat/{key_identifier}_{random_digits}"

        ac_text = getattr(story, 'acceptance_criteria', '') if story else (context_story.get('acceptance_criteria', '') if isinstance(context_story, dict) else '')
        if not ac_text:
            ac_text = "As specified in story acceptance criteria."
        elif len(ac_text) > 1200:
            ac_text = ac_text[:1200] + "..."

        step_dev_start = self._make_step(workflow_id, 'Comment', 'Post development started comment to Jira and transition to In Progress.')
        try:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Comment', level='jira',
                      message=f'💬 Jira comment posted: Development started on branch `{target_branch}`',
                      detail=f'Jira key: {jira_key}, new status: {in_progress_status}')
            CommentAgent(db=db, config=config).run({
                'story': context_story,
                'comment_type': 'ready_for_dev',
                'new_status': 'IN-PROGRESS',
                'workflow_id': workflow_id,
                'extra': {
                    'branch_name': target_branch,
                    'base_branch': base_branch,
                    'new_status': in_progress_status,
                    'acceptance_criteria': ac_text,
                    'target_repos': repo_details if isinstance(repo_details, list) else None,
                }
            }, workflow_id=workflow_id, step_record=step_dev_start)
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Comment', level='jira',
                      message=f'✅ Jira ticket {jira_key} moved → {in_progress_status}')
            logger.info(f"[Orchestrator] Jira {jira_key} comment posted and moved → {in_progress_status}")
        except Exception as e:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Comment', level='warning',
                      message=f'⚠️ Jira comment failed (non-fatal): {e}')
            logger.warning(f"[Orchestrator] Jira development started comment failed (non-fatal): {e}")

        # ═══════════════════════════════════════════════════════════
        # WORKSPACE ALLOCATION ⭐
        # Isolated Git workspace per workflow run
        # ═══════════════════════════════════════════════════════════
        workspaces_root = getattr(Config, 'WORKSPACES_DIR', os.path.abspath(os.path.join(current_app.root_path, '..', 'workspaces')))
        workspace_dir = os.path.join(workspaces_root, f"wf_{workflow_id}_{story_id or 0}")
        os.makedirs(workspace_dir, exist_ok=True)
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='RepoAnalysis', level='info',
                  message=f'📁 Isolated workspace allocated: `wf_{workflow_id}_{story_id or 0}`')

        # ═══════════════════════════════════════════════════════════
        # STEP 1.5 — REFERENCE SOURCE INGESTION (Jira Attachments, Git Links, KB)
        # Runs after intake passes, before RepoAnalysis, so references are available
        # ═══════════════════════════════════════════════════════════
        reference_collection = None
        try:
            from app.services.reference_source_service import ReferenceSourceService
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='ReferenceSource', level='info',
                      message='📎 Fetching multi-modal references (Jira attachments, Git links, KB)')
            ref_result = ReferenceSourceService.fetch_and_index_references(
                story=context_story,
                workflow_id=workflow_id
            )
            reference_collection = ref_result.get('collection_name')
            src_count = len(ref_result.get('sources', []))
            indexed_count = ref_result.get('indexed_count', 0)
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='ReferenceSource', level='success',
                      message=f'✅ Reference ingestion complete — {src_count} source(s), {indexed_count} chunks indexed',
                      detail=f'Collection: {reference_collection}')
        except Exception as ref_err:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='ReferenceSource', level='warning',
                      message=f'⚠️ Reference ingestion failed (non-fatal): {ref_err}')
            logger.warning(f"[Orchestrator] Reference source ingestion failed (non-fatal): {ref_err}")

        # ═══════════════════════════════════════════════════════════
        # STEP 2 — REPOSITORY ANALYSIS
        # CHANGE C (part 1): qa_feedback injected into RepoAnalysis context
        # ═══════════════════════════════════════════════════════════
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='RepoAnalysis', level='info',
                  message='🔍 Repository Analysis started — cloning & analyzing codebase')
        self._update_workflow_status(workflow, 'Running', 'RepoAnalysis')
        step2 = self._make_step(workflow_id, 'RepoAnalysis', 'Analyze repositories and build implementation map.')
        repo_result = RepoAnalysisAgent(db=db, config=config).run(
            {
                'story': context_story,
                'qa_feedback': qa_feedback,        # ← NEW: rework context for RAG re-focus
                'workflow_id': workflow_id,
                'workspace_dir': workspace_dir,
                'reference_collection': reference_collection,   # ← NEW: story refs from attachments/git
            },
            workflow_id=workflow_id, step_record=step2
        )

        results['repo_analysis'] = repo_result.output

        if not repo_result.success:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='RepoAnalysis', level='error',
                      message=f'❌ Repository Analysis FAILED: {repo_result.error}')
            self._update_workflow_status(workflow, 'Failed', 'RepoAnalysis')
            self._handle_pipeline_failure(workflow, story, context_story, config,
                                          workflow_id, story_id, 'Repository Analysis', repo_result.error,
                                          workspace_dir=workspace_dir, target_branch=target_branch)
            return {"success": False, "stage": "repo_analysis", "error": repo_result.error, "results": results}

        # ── Clarification Gate: pause pipeline if RepoAnalysis is uncertain ──
        if repo_result.success and isinstance(repo_result.output, dict) and repo_result.output.get('needs_clarification'):
            from app.agents.clarification_agent import ClarificationAgent
            clarif_question = repo_result.output.get('clarification_question', 'DEVAA needs your input to proceed.')
            clarif_options = repo_result.output.get('clarification_options')

            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Clarification', level='warning',
                      message='⏸️ Pipeline paused — DEVAA needs PO clarification before proceeding',
                      detail=clarif_question)
            self._update_workflow_status(workflow, 'needs_clarification', 'Clarification')

            step_clarif = self._make_step(workflow_id, 'Clarification', 'Post clarification request to Jira and email PO.')
            ClarificationAgent(db=db, config=config).run({
                'story': context_story,
                'workflow_id': workflow_id,
                'clarification_question': clarif_question,
                'clarification_options': clarif_options,
            }, workflow_id=workflow_id, step_record=step_clarif)

            return {
                "success": True,
                "stage": "clarification",
                "needs_clarification": True,
                "clarification_question": clarif_question,
                "clarification_options": clarif_options,
                "results": results
            }

        files_count = len(repo_result.output.get('files', [])) if isinstance(repo_result.output, dict) else '?'
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='RepoAnalysis', level='success',
                  message=f'✅ Repository Analysis complete — implementation map built',
                  detail=f'{files_count} relevant files identified')
        implementation_map = repo_result.output
        # Pass repo_dir_map through to context so DeveloperAgent and BranchPRAgent can use it
        repo_dir_map = implementation_map.get('repo_dir_map', {})

        # ═══════════════════════════════════════════════════════════
        # NEW STEP: TRIAGE / INTENT CLASSIFICATION (Smart Rework)
        # ═══════════════════════════════════════════════════════════
        if is_rework and qa_feedback:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Triage', level='info',
                      message='🧠 Triage Agent analyzing codebase against your feedback...')
            self._update_workflow_status(workflow, 'Running', 'Triage')
            try:
                from app.services.llm_service import LLMService
                import json
                
                files_found = implementation_map.get('files', []) if isinstance(implementation_map, dict) else []
                impl_summary = implementation_map.get('analysis', '') if isinstance(implementation_map, dict) else str(implementation_map)[:2000]
                
                triage_prompt = (
                    f"You are DEVAA Triage Agent. A QA reviewer has rejected this story and left feedback.\n\n"
                    f"QA REJECTION FEEDBACK: \"{qa_feedback}\"\n\n"
                    f"CURRENT CODEBASE STATE:\n{impl_summary}\n"
                    f"Files identified: {[f.get('path') for f in files_found if isinstance(f, dict)]}\n\n"
                    "CLASSIFICATION RULES (follow strictly):\n"
                    "1. 'NEEDS_CODE_CHANGE' — Use this if:\n"
                    "   - The reviewer mentions code is in the wrong place, wrong file, wrong layer (frontend/backend)\n"
                    "   - The reviewer asks to 'check', 'fix', 'move', 'correct', 'implement', 'add', or 'update' anything\n"
                    "   - The feedback implies the implementation is incorrect or incomplete\n"
                    "   - You are even slightly unsure — DEFAULT TO THIS\n"
                    "   - The feedback is in any language and describes a problem with the code\n"
                    "2. 'ALREADY_DONE' — Use ONLY if:\n"
                    "   - The reviewer is explicitly saying 'Looks good', 'Approved', 'LGTM', or similar positive approval\n"
                    "   - AND you can confirm from the code analysis that the work is genuinely complete\n"
                    "3. 'NEEDS_CLARIFICATION' — Use ONLY as an absolute last resort if:\n"
                    "   - The feedback is completely meaningless (random characters, empty, incomprehensible)\n"
                    "   - There is truly zero indication of what needs to change\n"
                    "   - NEVER use this just because the feedback is brief or directive\n\n"
                    "IMPORTANT: When a reviewer says code is in the wrong place or needs to be checked — that is ALWAYS NEEDS_CODE_CHANGE.\n\n"
                    "Respond ONLY with a JSON object: {\"intent\": \"<CATEGORY>\", \"reply\": \"<Brief acknowledgment of the feedback in the reviewer's language, stating what will be fixed>\"}"
                )
                
                triage_resp = LLMService.generate_response(
                    prompt=triage_prompt,
                    system_instruction="You are DEVAA Triage Agent. Respond ONLY with valid JSON.",
                    agent_name="TriageAgent"
                )
                triage_resp = triage_resp.strip()
                if triage_resp.startswith("```"):
                    triage_resp = triage_resp.split("```")[1]
                    if triage_resp.lower().startswith("json"):
                        triage_resp = triage_resp[4:]
                
                parsed_triage = json.loads(triage_resp.strip())
                triage_intent = parsed_triage.get('intent', 'NEEDS_CODE_CHANGE').upper()
                triage_reply = parsed_triage.get('reply', 'I have analyzed your request.')
                
                if triage_intent in ['ALREADY_DONE', 'NEEDS_CLARIFICATION']:
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Triage', level='success',
                              message=f'✅ No code changes required ({triage_intent}). Replying to user.',
                              detail=triage_reply)
                    
                    step_triage_comment = self._make_step(workflow_id, 'Comment', f'Post Triage reply: {triage_intent}')
                    CommentAgent(db=db, config=config).run({
                        'story': context_story,
                        'comment_type': 'general',
                        'new_status': getattr(story, 'status', 'TO-DO'),
                        'workflow_id': workflow_id,
                        'extra': {
                            'body': f"🤖 *DEVAA Triage*: {triage_reply}"
                        }
                    }, workflow_id=workflow_id, step_record=step_triage_comment)
                    
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Orchestrator', level='success',
                              message='🎉 Pipeline COMPLETE — Responded conversationally without PR.')
                              
                    self._update_workflow_status(workflow, 'Completed', 'Triage')
                    return {"success": True, "stage": "triage_exit", "reply": triage_reply, "results": results}
                
                else:
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Triage', level='info',
                              message=f'🛠️ Triage concluded code changes are needed. Proceeding to Developer Agent.',
                              detail=f'Reasoning (Reply Draft): {triage_reply}')
            except Exception as e:
                logger.warning(f"[Orchestrator] Triage agent failed: {e}")
                log_event(story_id=story_id or 0, workflow_id=workflow_id,
                          agent='Triage', level='warning',
                          message=f'⚠️ Triage failed, defaulting to development. Error: {e}')

        # ═══════════════════════════════════════════════════════════
        # STEP 3+4 — DEVELOPER ↔ VALIDATOR SELF-CORRECTION LOOP
        # CHANGE C (part 2): qa_feedback injected into Validator context
        # ═══════════════════════════════════════════════════════════
        developer_output = None
        validation_passed = False
        loop_count = 0
        validator_qa_feedback = qa_feedback   # human QA feedback (rework) carried into validator

        while loop_count < self.max_loops:
            loop_count += 1
            self._update_workflow_status(workflow, 'Running', 'Developer')
            workflow.loop_iteration = loop_count
            db.session.commit()

            # Developer — qa_feedback already injected from previous runs or rework
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Developer', level='info',
                      message=f'⚙️ Developer Agent started (iteration {loop_count}/{self.max_loops}) — writing code')
            step_dev = self._make_step(workflow_id, 'Developer',
                                        f'Generate implementation (iteration {loop_count}).', loop_count)
            dev_result = DeveloperAgent(db=db, config=config).run({
                'story': context_story,
                'implementation_map': implementation_map,
                'qa_feedback': validator_qa_feedback,   # human QA or validator feedback
                'loop_iteration': loop_count,
                'workflow_id': workflow_id,
                'workspace_dir': workspace_dir,
                'repo_dir_map': repo_dir_map,           # multi-repo routing map
                'reference_collection': reference_collection,
            }, workflow_id=workflow_id, step_record=step_dev)


            if not dev_result.success:
                log_event(story_id=story_id or 0, workflow_id=workflow_id,
                          agent='Developer', level='error',
                          message=f'❌ Developer Agent FAILED (iteration {loop_count}): {dev_result.error}')
                self._update_workflow_status(workflow, 'Failed', 'Developer')
                self._handle_pipeline_failure(workflow, story, context_story, config,
                                              workflow_id, story_id, f'Developer Agent (iteration {loop_count})', dev_result.error,
                                              workspace_dir=workspace_dir, target_branch=target_branch)
                return {"success": False, "stage": "developer", "error": dev_result.error, "results": results}

            developer_output = dev_result.output
            results[f'developer_loop_{loop_count}'] = developer_output
            changes_count = len(developer_output.get('changes', [])) if isinstance(developer_output, dict) else 0
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Developer', level='success',
                      message=f'✅ Developer Agent done — {changes_count} file(s) modified')

            # ── CHANGED FILES RE-INDEX ⭐ ──────────────────────────────
            try:
                rag_svc = RagService.get_instance()
                overlay_col = rag_svc.get_workflow_overlay(workflow_id=workflow_id, story_id=story_id or 0)
                active_repo_dir = (
                    developer_output.get('repo_dir')
                    or implementation_map.get('repo_dir')
                    or workspace_dir
                )
                changes = developer_output.get('changes', [])
                if overlay_col and changes:
                    total_updated = 0
                    total_tombstoned = 0
                    if repo_dir_map:
                        grouped = {}
                        for ch in changes:
                            t_repo = (ch.get('target_repo') or '').strip()
                            r_dir = repo_dir_map.get(t_repo) if t_repo in repo_dir_map else active_repo_dir
                            if r_dir:
                                grouped.setdefault(r_dir, []).append(ch)
                        for r_dir, r_changes in grouped.items():
                            res = rag_svc.record_workflow_changes(overlay_col, r_dir, r_changes)
                            total_updated += len(res.get("updated_files", []))
                            total_tombstoned += len(res.get("tombstoned_files", []))
                    elif active_repo_dir:
                        res = rag_svc.record_workflow_changes(overlay_col, active_repo_dir, changes)
                        total_updated += len(res.get("updated_files", []))
                        total_tombstoned += len(res.get("tombstoned_files", []))

                    log_event(
                        story_id=story_id or 0, workflow_id=workflow_id,
                        agent='Developer', level='info',
                        message=f'⚡ Changed Files Re-indexed into Overlay ({total_updated} file(s) updated, {total_tombstoned} deleted)',
                        detail=f'Collection: {overlay_col.name}'
                    )
                    logger.info(f"[Orchestrator] Changed files re-indexed into {overlay_col.name}: updated={total_updated}, tombstoned={total_tombstoned}")
            except Exception as rag_err:
                logger.warning(f"[Orchestrator] Failed to re-index changed files into workflow overlay: {rag_err}")

            # Validator — qa_feedback injected so it verifies rejected criteria too
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Validator', level='info',
                      message=f'🔬 Validator Agent started (iteration {loop_count}) — checking acceptance criteria')
            self._update_workflow_status(workflow, 'Running', 'Validator')
            step_val = self._make_step(workflow_id, 'Validator',
                                        f'Validate implementation (iteration {loop_count}).', loop_count)
            val_result = ValidatorAgent(db=db, config=config).run({
                'story': context_story,
                'implementation_map': implementation_map,
                'developer_output': developer_output,
                'loop_iteration': loop_count,
                'qa_feedback': validator_qa_feedback,   # ← NEW: rework QA context
                'workflow_id': workflow_id,
                'workspace_dir': workspace_dir,
                'repo_dir_map': repo_dir_map,
            }, workflow_id=workflow_id, step_record=step_val)

            results[f'validator_loop_{loop_count}'] = val_result.output

            if val_result.success:
                validation_passed = True
                log_event(story_id=story_id or 0, workflow_id=workflow_id,
                          agent='Validator', level='success',
                          message=f'✅ Validator passed on iteration {loop_count} — all acceptance criteria met')
                self._record_metric(workflow_id, story_id, 'acceptance_criteria_coverage', 1.0,
                                     f'Passed on iteration {loop_count}')
                self._record_metric(workflow_id, story_id, 'loop_iterations', float(loop_count))
                break
            else:
                # Update feedback for next dev iteration (validator feedback takes priority)
                val_out = val_result.output if isinstance(val_result.output, dict) else {}
                validator_qa_feedback = val_out.get('feedback_for_developer', '') or validator_qa_feedback or ''
                if loop_count < self.max_loops:
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Validator', level='warning',
                              message=f'⚠️ Validator rejected iteration {loop_count} — retrying with feedback',
                              detail=str(validator_qa_feedback)[:300])
                else:
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Validator', level='warning',
                              message=f'⚠️ Validator rejected iteration {loop_count} (max iterations reached)',
                              detail=str(validator_qa_feedback)[:300])
                logger.info(f"[Orchestrator] Validator rejected (loop {loop_count}). Feedback: {str(validator_qa_feedback)[:100]}")

        if not validation_passed:
            changes = developer_output.get('changes', []) if developer_output else []
            last_val_out = results.get(f'validator_loop_{loop_count}', {}) or {}
            det_failed = last_val_out.get('deterministic_passed') is False
            strict_gate = bool(config.get('STRICT_VALIDATOR_GATE', False))
            if changes and not (strict_gate and det_failed):
                logger.info(f"[Orchestrator] Self-correction completed {loop_count} iterations with {len(changes)} code change(s). Forwarding to real PR and QA-TESTING for human verification.")
                validation_passed = True
                if det_failed and isinstance(developer_output, dict):
                    det_errs = last_val_out.get('deterministic_errors') or []
                    developer_output['summary'] = (
                        (developer_output.get('summary') or '')
                        + "\n\n⚠️ Deterministic Check Warnings (Requires QA Verification):\n"
                        + "\n".join(f"- {e}" for e in det_errs)
                    ).strip()
                self._record_metric(workflow_id, story_id, 'acceptance_criteria_coverage', 0.9,
                                     f'Completed {loop_count} iterations with code changes, forwarded to QA review')
                self._record_metric(workflow_id, story_id, 'loop_iterations', float(loop_count))
                log_event(story_id=story_id or 0, workflow_id=workflow_id,
                          agent='Validator', level='warning',
                          message=f'⚠️ Max self-correction iterations ({loop_count}/{self.max_loops}) reached with {len(changes)} change(s) — proceeding to PR for QA review',
                          detail=str(last_val_out.get('deterministic_errors') or '')[:300])
            else:
                logger.warning(f"[Orchestrator] Max loop iterations ({self.max_loops}) reached without code or validation pass.")
                self._record_metric(workflow_id, story_id, 'acceptance_criteria_coverage', 0.0,
                                     f'Failed after {self.max_loops} iterations')
                self._update_workflow_status(workflow, 'Failed', 'Validator')
                val_err = (
                    f"Deterministic validation failed after {self.max_loops} iterations: {last_val_out.get('deterministic_errors')}"
                    if (strict_gate and det_failed)
                    else f"Max loop iterations ({self.max_loops}) reached without changes. Human review required."
                )
                self._handle_pipeline_failure(workflow, story, context_story, config,
                                              workflow_id, story_id, f'Validator (after {self.max_loops} iterations)', val_err,
                                              workspace_dir=workspace_dir, target_branch=target_branch)
                return {
                    "success": False,
                    "stage": "validator",
                    "error": val_err,
                    "results": results
                }

        # ═══════════════════════════════════════════════════════════
        # STEP 5 — BRANCH & PR
        # ═══════════════════════════════════════════════════════════
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='BranchPR', level='info',
                  message=f'🌿 BranchPR Agent started — creating branch `{target_branch}` and raising PR')
        self._update_workflow_status(workflow, 'Running', 'BranchPR')
        step5 = self._make_step(workflow_id, 'BranchPR', 'Create feature branch and pull request.')
        pr_result = BranchPRAgent(db=db, config=config).run({
            'story': context_story,
            'workflow_id': workflow_id,
            'developer_output': developer_output,
            'target_branch': target_branch,
            'base_branch': base_branch,
            'triggered_by_user_id': triggered_by_user_id,
            'workspace_dir': workspace_dir,
            'repo_dir': implementation_map.get('repo_dir'),
            'repo_dir_map': repo_dir_map,   # multi-repo routing: name→path
        }, workflow_id=workflow_id, step_record=step5)

        results['branch_pr'] = pr_result.output

        if not pr_result.success:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='BranchPR', level='error',
                      message=f'❌ BranchPR Agent FAILED: {pr_result.error}')
            self._update_workflow_status(workflow, 'Failed', 'BranchPR')
            self._handle_pipeline_failure(workflow, story, context_story, config,
                                          workflow_id, story_id, 'Branch & PR Creation', pr_result.error,
                                          workspace_dir=workspace_dir, target_branch=target_branch)
            return {"success": False, "stage": "branch_pr", "error": pr_result.error, "results": results}

        pr_out = pr_result.output

        # ═══════════════════════════════════════════════════════════
        # CHANGE D — Evidence generation + Jira attachment
        # ═══════════════════════════════════════════════════════════
        evidence_bytes = None
        evidence_filename = None
        try:
            from app.utils.evidence_builder import EvidenceBuilder

            # Count guardrail events for this workflow
            from app.models.devaa_models import GuardrailEvent
            guardrail_count = GuardrailEvent.query.filter_by(workflow_id=workflow_id).count()

            evidence_md, evidence_filename = EvidenceBuilder.build(
                story=context_story,
                workflow_id=workflow_id,
                pr_output=pr_out,
                developer_output=developer_output,
                loop_count=loop_count,
                guardrail_count=guardrail_count
            )
            evidence_bytes = evidence_md.encode('utf-8')

            # Save evidence.md locally to backend/evidence folder
            try:
                backend_root = os.path.abspath(os.path.join(current_app.root_path, '..'))
                evidence_dir = os.path.join(backend_root, 'evidence')
                os.makedirs(evidence_dir, exist_ok=True)
                local_evidence_path = os.path.join(evidence_dir, evidence_filename)
                with open(local_evidence_path, 'w', encoding='utf-8') as ef:
                    ef.write(evidence_md)
                logger.info(f"[Orchestrator] Saved evidence locally to {local_evidence_path}")
            except Exception as fe:
                logger.warning(f"[Orchestrator] Failed to write local evidence file: {fe}")

            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='BranchPR', level='success',
                      message=f'✅ PR raised: {pr_out.get("pr_url", "(url pending)")}',
                      detail=f'Branch: {pr_out.get("branch_name")}')

            # ── NOTE: Per DEVAA policy, Evidence is NOT attached to Jira (Jira attachments are strictly input references)
            # Full evidence is stored in DEVAA DB and preserved in backend/evidence for PO Dashboard download & view.
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Orchestrator', level='info',
                      message=f'📄 Evidence report `{evidence_filename}` saved in `backend/evidence/` & DB for PO Dashboard')

            # ── Point 6: Dispatch Pipeline Completion & Evidence Email ──
            try:
                from app.services.email_service import EmailService
                changed_files_list = []
                if isinstance(developer_output, dict):
                    changed_files_list = [c.get('file') for c in developer_output.get('changes', []) if isinstance(c, dict)]
                email_res = EmailService.send_pipeline_completion_email(
                    story=context_story,
                    pr_data={
                        "pr_url": pr_out.get("pr_url"),
                        "pr_number": pr_out.get("pr_number"),
                        "branch_name": pr_out.get("branch_name"),
                        "changed_files": changed_files_list,
                    },
                    evidence_md=evidence_md,
                    workflow_id=workflow_id,
                )
                if email_res.get("sent"):
                    recip_str = ", ".join(email_res.get("attempted_recipients", []))
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Orchestrator', level='success',
                              message=f'📧 Pipeline completion email delivered to: {recip_str}')
                else:
                    log_event(story_id=story_id or 0, workflow_id=workflow_id,
                              agent='Orchestrator', level='info',
                              message=f'📧 Pipeline completion notification logged (SMTP: {email_res.get("error", "simulated")})')
            except Exception as mail_err:
                logger.warning(f"[Orchestrator] Completion email notification failed (non-fatal): {mail_err}")

        except Exception as e:
            log_event(story_id=story_id or 0, workflow_id=workflow_id,
                      agent='Orchestrator', level='warning',
                      message=f'⚠️ Evidence generation failed (non-fatal): {e}')
            logger.warning(f"[Orchestrator] Evidence generation failed (non-fatal): {e}")

        # ═══════════════════════════════════════════════════════════
        # STEP 6 — COMMENT (task done, PR raised → QA-TESTING)
        # ═══════════════════════════════════════════════════════════
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='Comment', level='jira',
                  message='💬 Jira comment posted: Task done & PR raised — moving to QA-TESTING')
        self._update_workflow_status(workflow, 'Running', 'Comment')
        step6 = self._make_step(workflow_id, 'Comment', 'Post task-done comment, move to QA-TESTING.')
        CommentAgent(db=db, config=config).run({
            'story': context_story,
            'comment_type': 'task_done_pr_raised',
            'new_status': 'QA-TESTING',
            'workflow_id': workflow_id,
            'extra': {
                'pr_url': pr_out.get('pr_url', '#'),
                'branch_name': pr_out.get('branch_name', ''),
                'repo_name': pr_out.get('repo_name', 'Primary Repository'),
                'secondary_pr_url': pr_out.get('secondary_pr_url'),
                'secondary_branch_name': pr_out.get('secondary_branch_name') or pr_out.get('branch_name', ''),
                'secondary_repo_name': pr_out.get('secondary_repo_name'),
                'pr_summary': developer_output.get('summary', ''),
                'evidence_filename': evidence_filename or 'evidence.md',
            }
        }, workflow_id=workflow_id, step_record=step6)

        # ── Final workflow state ──────────────────────────────────
        self._update_workflow_status(workflow, 'Awaiting QA', 'Comment')
        log_event(story_id=story_id or 0, workflow_id=workflow_id,
                  agent='Orchestrator', level='success',
                  message='🎉 Pipeline COMPLETE — Awaiting QA review',
                  detail=f'PR: {pr_out.get("pr_url")} | Loops: {loop_count}')

        # Clean up temporary workspace directory on successful pipeline completion
        try:
            if workspace_dir and os.path.exists(workspace_dir):
                from app.services.cleanup_service import CleanupService
                CleanupService.cleanup_workspace_dir(workspace_dir)
        except Exception as ws_err:
            logger.warning(f"[Orchestrator] Failed to cleanup workspace after success: {ws_err}")

        logger.info(f"[Orchestrator] Workflow {workflow_id} complete. PR: {pr_out.get('pr_url')}. Awaiting QA.")
        return {
            "success": True,
            "workflow_id": workflow_id,
            "status": "Awaiting QA",
            "pr_url": pr_out.get('pr_url'),
            "branch_name": pr_out.get('branch_name'),
            "loop_iterations": loop_count,
            "evidence_file": evidence_filename,
            "results": results
        }
