from flask import Blueprint, request, jsonify
from app.utils.responses import api_response
from app import db
from app.models.devaa_models import QAReview, PullRequest, AuditLog
from app.models.story import Story
from app.models.workflow import Workflow
from app.models.user import User
from app.utils.auth import require_auth, require_role
import logging

qa_bp = Blueprint('qa', __name__)
logger = logging.getLogger(__name__)


@qa_bp.route('/queue', methods=['GET'])
@require_auth
@require_role(['QA Reviewer', 'Admin'])
def qa_queue():
    """
    QA queue — stories in QA-TESTING status with open PRs.
    QA Reviewer / Admin only.
    """
    # Auto-heal: Ensure stories with open PRs and Awaiting QA / Completed workflows are in QA-TESTING
    open_prs = PullRequest.query.filter_by(pr_status='open').all()
    for opr in open_prs:
        s = Story.query.get(opr.story_id) if opr.story_id else None
        if s and s.status != 'QA-TESTING' and s.status != 'DONE':
            wf = Workflow.query.filter_by(story_id=s.id).order_by(Workflow.created_at.desc()).first()
            if wf and wf.status in ('Awaiting QA', 'Completed'):
                s.status = 'QA-TESTING'
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()

    stories_in_qa = Story.query.filter_by(status='QA-TESTING').order_by(Story.updated_at.desc()).all()

    result = []
    for story in stories_in_qa:
        # Get the most recent workflow
        workflow = Workflow.query.filter_by(story_id=story.id).order_by(Workflow.created_at.desc()).first()
        pr = PullRequest.query.filter_by(story_id=story.id, pr_status='open').first()

        result.append({
            **story.to_dict(),
            'workflow': {
                'id': workflow.id,
                'status': workflow.status,
                'current_agent': workflow.current_agent,
                'loop_iteration': workflow.loop_iteration,
            } if workflow else None,
            'pr': pr.to_dict() if pr else None,
        })

    return api_response(200, True, "Success", result)


@qa_bp.route('/approved', methods=['GET'])
@require_auth
@require_role(['QA Reviewer', 'Admin', 'Product Owner', 'Engineering Lead'])
def qa_approved():
    """
    List all stories approved or rejected by QA with review details, reviewer, PR, and workflow metadata.
    """
    reviews = QAReview.query.filter(QAReview.decision.in_(['approved', 'rejected'])).order_by(QAReview.created_at.desc()).all()

    result = []
    seen_story_ids = set()

    for review in reviews:
        story = Story.query.get(review.story_id) if review.story_id else None
        if not story:
            continue
        seen_story_ids.add(story.id)

        pr = PullRequest.query.get(review.pr_id) if review.pr_id else None
        if not pr and review.story_id:
            pr = PullRequest.query.filter_by(story_id=review.story_id).order_by(PullRequest.id.desc()).first()

        workflow = Workflow.query.get(review.workflow_id) if review.workflow_id else None
        reviewer = User.query.get(review.reviewer_id) if review.reviewer_id else None

        result.append({
            'review_id': review.id,
            'story_id': story.id,
            'story': story.to_dict(),
            'decision': review.decision,
            'comments': review.comments or '',
            'approved_at': review.created_at.isoformat() if review.created_at else None,
            'reviewer': {
                'id': reviewer.id,
                'name': reviewer.name,
                'email': reviewer.email
            } if reviewer else None,
            'pr': pr.to_dict() if pr else None,
            'workflow': {
                'id': workflow.id,
                'status': workflow.status,
                'current_agent': workflow.current_agent,
                'created_at': workflow.created_at.isoformat() if workflow.created_at else None,
            } if workflow else None,
        })

    # Include any DONE stories not yet in seen_story_ids
    done_stories = Story.query.filter_by(status='DONE').order_by(Story.updated_at.desc()).all()
    for story in done_stories:
        if story.id in seen_story_ids:
            continue

        pr = PullRequest.query.filter_by(story_id=story.id).order_by(PullRequest.id.desc()).first()
        workflow = Workflow.query.filter_by(story_id=story.id).order_by(Workflow.id.desc()).first()

        result.append({
            'review_id': None,
            'story_id': story.id,
            'story': story.to_dict(),
            'decision': 'approved',
            'comments': 'Approved and merged to target branch.',
            'approved_at': (story.updated_at or story.created_at).isoformat() if (story.updated_at or story.created_at) else None,
            'reviewer': {
                'id': None,
                'name': 'QA Reviewer',
                'email': 'qa@devaa.local'
            },
            'pr': pr.to_dict() if pr else None,
            'workflow': {
                'id': workflow.id,
                'status': workflow.status,
                'current_agent': workflow.current_agent,
                'created_at': workflow.created_at.isoformat() if workflow.created_at else None,
            } if workflow else None,
        })

    return api_response(200, True, "Success", result)



def _collect_pr_targets(pr, story, default_base_branch: str, default_repo_url: str = '') -> list:
    """
    Collect all GitHub Pull Request targets associated with a PullRequest row
    (primary and optional secondary repository PRs).
    """
    repo_details = getattr(story, 'repository_details', None)
    if isinstance(repo_details, str):
        try:
            import json
            repo_details = json.loads(repo_details)
        except Exception:
            repo_details = []
    story_branch = getattr(story, 'source_branch', None)

    def _resolve_branch(repo_idx: int) -> str:
        if isinstance(repo_details, list) and len(repo_details) > repo_idx and isinstance(repo_details[repo_idx], dict):
            if repo_details[repo_idx].get('branch'):
                return str(repo_details[repo_idx]['branch']).strip()
        if story_branch:
            return str(story_branch).strip()
        return default_base_branch

    targets = []
    if pr.pr_number and pr.pr_url and pr.pr_url != 'skipped':
        repo_url = pr.pr_url.split('/pull/')[0] if '/pull/' in pr.pr_url else default_repo_url
        targets.append({
            "key": "primary",
            "repo_name": pr.repo_name or "Primary Repository",
            "pr_number": pr.pr_number,
            "pr_url": pr.pr_url,
            "repo_url": repo_url,
            "branch_name": pr.branch_name,
            "base_branch": _resolve_branch(0),
        })

    if pr.secondary_pr_number and pr.secondary_pr_url and pr.secondary_pr_url != 'skipped':
        sec_repo_url = pr.secondary_pr_url.split('/pull/')[0] if '/pull/' in pr.secondary_pr_url else default_repo_url
        targets.append({
            "key": "secondary",
            "repo_name": pr.secondary_repo_name or "Secondary Repository",
            "pr_number": pr.secondary_pr_number,
            "pr_url": pr.secondary_pr_url,
            "repo_url": sec_repo_url,
            "branch_name": pr.secondary_branch_name or pr.branch_name,
            "base_branch": _resolve_branch(1),
        })

    return targets


def _merge_single_pr_target(gh_service, target: dict, commit_title: str, commit_msg: str) -> dict:
    """
    Merge one GitHub PR target cleanly, treating already-merged PRs as satisfied
    and attempting auto-sync/rebase once on 405/409/conflict errors.
    """
    repo_url = target["repo_url"]
    pr_number = target["pr_number"]
    base_branch = target["base_branch"]
    branch_name = target["branch_name"]

    pr_details = gh_service.get_pr_details(repo_url, pr_number)
    if pr_details.get("merged"):
        logger.info(f"[QA] PR #{pr_number} ({target['repo_name']}) is already merged on GitHub.")
        return {"merged": True, "already_merged": True, "message": "Already merged on GitHub"}

    merge_res = gh_service.merge_pr(
        repo_url=repo_url,
        pr_number=pr_number,
        commit_title=commit_title,
        commit_message=commit_msg,
        merge_method="squash"
    )

    if not merge_res.get("merged") and (
        merge_res.get("status_code") in (405, 409) or
        "conflict" in str(merge_res.get("error", "")).lower()
    ):
        # Re-check in case 405 happened because PR was already merged
        pr_details_retry = gh_service.get_pr_details(repo_url, pr_number)
        if pr_details_retry.get("merged"):
            return {"merged": True, "already_merged": True, "message": "Already merged on GitHub"}

        if branch_name:
            logger.info(f"[QA] Merge conflict/block for PR #{pr_number} ({target['repo_name']}). Attempting auto-sync with '{base_branch}'...")
            sync_res = gh_service.sync_feature_branch_with_base(
                repo_url=repo_url,
                branch_name=branch_name,
                base_branch=base_branch
            )
            if sync_res.get("success"):
                logger.info(f"[QA] Auto-sync succeeded for {target['repo_name']}. Retrying squash merge for PR #{pr_number}...")
                merge_res = gh_service.merge_pr(
                    repo_url=repo_url,
                    pr_number=pr_number,
                    commit_title=commit_title,
                    commit_message=commit_msg,
                    merge_method="squash"
                )

    return merge_res


@qa_bp.route('/<int:story_id>/decision', methods=['POST'])
@require_auth
@require_role(['QA Reviewer'])
def submit_qa_decision(story_id):
    """
    Submit a QA approve or reject decision for a story.
    This is the HUMAN-IN-THE-LOOP gate per Section 7 of the DEVAA spec.
    QA Reviewer ONLY — no other role (including Admin) can merge.
    """
    story = Story.query.get_or_404(story_id)
    if story.status != 'QA-TESTING':
        pr_check = PullRequest.query.filter_by(story_id=story_id, pr_status='open').first()
        if pr_check:
            story.status = 'QA-TESTING'
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
        else:
            return api_response(409, False, f"Story is not in QA-TESTING state (current: {story.status})")
    data = request.get_json() or {}
    decision = data.get('decision', '').lower()
    comments = data.get('comments', '').strip()

    if decision not in ('approved', 'rejected'):
        return api_response(400, False, "decision must be 'approved' or 'rejected'")

    if decision == 'rejected' and not comments:
        return api_response(400, False, "Comments are required for rejection to enable rework.")

    # Find the open PR for this story
    pr = PullRequest.query.filter_by(story_id=story_id, pr_status='open').first()
    if not pr:
        return api_response(404, False, "No open PR found for this story.")

    from app.services.github_service import GitHubService
    from flask import current_app

    default_base_branch = current_app.config.get('GITHUB_DEFAULT_BASE_BRANCH', 'main')
    default_repo_url = current_app.config.get('GITHUB_BASE_URL', '')
    all_targets = _collect_pr_targets(pr, story, default_base_branch, default_repo_url)

    # Delegate to approve/reject endpoints via internal logic
    merged_prs = []
    if decision == 'approved':
        requested_targets = data.get('merge_targets')
        if requested_targets is not None and all_targets:
            if not isinstance(requested_targets, list) or len(requested_targets) == 0:
                return api_response(400, False, "Select at least one PR to merge.")
            requested_set = {str(t).strip().lower() for t in requested_targets}
            selected_targets = [t for t in all_targets if t['key'] in requested_set]
            if not selected_targets:
                return api_response(400, False, "No matching PR targets found for selection.")
        else:
            # Default: merge ALL associated repository PRs together
            selected_targets = all_targets

        failed_prs = []
        story_key = story.jira_story_key or f"STORY-{story.id}"

        for target in selected_targets:
            try:
                gh_service = GitHubService.from_app_config(target["repo_url"])
                commit_title = f"feat({story_key}): {story.title} (PR #{target['pr_number']})"
                commit_msg = f"Approved by QA Reviewer #{request.current_user.id}.\nDEVAA Automated Implementation."
                merge_res = _merge_single_pr_target(gh_service, target, commit_title, commit_msg)

                if merge_res.get("merged"):
                    merged_prs.append({
                        "key": target["key"],
                        "repo_name": target["repo_name"],
                        "pr_number": target["pr_number"],
                        "pr_url": target["pr_url"],
                        "already_merged": bool(merge_res.get("already_merged", False)),
                    })
                    logger.info(f"[QA] Merged PR #{target['pr_number']} ({target['repo_name']}) into {target['base_branch']}.")
                else:
                    err_msg = merge_res.get("error", "Merge failed on GitHub")
                    failed_prs.append({
                        "key": target["key"],
                        "repo_name": target["repo_name"],
                        "pr_number": target["pr_number"],
                        "pr_url": target["pr_url"],
                        "error": err_msg,
                    })
                    logger.warning(f"[QA] Merge blocked for PR #{target['pr_number']} ({target['repo_name']}): {err_msg}")
            except Exception as gh_err:
                logger.error(f"[QA] Error calling GitHub merge API for {target['repo_name']} #{target['pr_number']}: {gh_err}")
                failed_prs.append({
                    "key": target["key"],
                    "repo_name": target["repo_name"],
                    "pr_number": target["pr_number"],
                    "pr_url": target["pr_url"],
                    "error": str(gh_err),
                })

        # ── CRITICAL GUARD: Block DONE transition if ANY selected PR failed to merge ──
        if failed_prs:
            merged_summary = ", ".join(f"{m['repo_name']} #{m['pr_number']}" for m in merged_prs) or "none"
            failed_summary = "; ".join(f"{f['repo_name']} #{f['pr_number']}: {f['error']}" for f in failed_prs)
            try:
                from app.models.devaa_models import PipelineLog
                p_log = PipelineLog(
                    story_id=story_id,
                    workflow_id=pr.workflow_id,
                    agent='QA Reviewer',
                    level='error',
                    message=f"❌ Merge Blocked on GitHub ({failed_summary}). Merged: {merged_summary}. Story remains in QA-TESTING."
                )
                db.session.add(p_log)
                db.session.commit()
            except Exception:
                pass

            return jsonify({
                "status_code": 409,
                "is_success": False,
                "message": f"Merge failed for: {failed_summary}",
                "error": f"Merge failed for: {failed_summary}",
                "details": f"Merged: [{merged_summary}]. Failed: [{failed_summary}]. Use Re-sync or resolve on GitHub and retry Approve & Merge.",
                "story_id": story_id,
                "can_resync": True,
                "merged_prs": merged_prs,
                "failed_prs": failed_prs,
                "data": None,
            }), 409

        pr.pr_status = 'merged'
        from datetime import datetime
        pr.merged_by = request.current_user.id
        pr.merged_at = datetime.utcnow()
        story.status = 'DONE'
        workflow = Workflow.query.get(pr.workflow_id)
        if workflow:
            workflow.status = 'Completed'
        new_status = 'DONE'

        # Clean up mutable workflow overlay (immutable Base Index remains intact)
        try:
            from app.services.rag_service import RagService
            RagService.get_instance().purge_workflow_overlay(workflow_id=pr.workflow_id, story_id=story_id)
            logger.info(f"[QA] Successfully purged overlay collection for workflow {pr.workflow_id}, story {story_id}")
        except Exception as purge_err:
            logger.warning(f"[QA] Could not purge workflow overlay: {purge_err}")

        # Live pipeline log for all merged PRs
        try:
            from app.models.devaa_models import PipelineLog
            if merged_prs:
                pr_labels = ", ".join(f"{m['repo_name']} #{m['pr_number']}" for m in merged_prs)
                msg = f"🔀 GitHub PR(s) successfully merged into base branch: {pr_labels}."
            else:
                msg = f"🔀 GitHub PR #{pr.pr_number} successfully marked merged."
            p_log = PipelineLog(story_id=story_id, workflow_id=pr.workflow_id, agent='QA Reviewer', level='success', message=msg)
            db.session.add(p_log)
        except Exception:
            pass
    else:
        pr.pr_status = 'rejected'
        story.status = 'TO-DO'
        new_status = 'TO-DO'

        # Close ALL rejected PRs (primary + secondary) on GitHub so no stale PR hangs open
        close_comment = (
            f"⛔ **QA Review: Changes Rejected by DEVAA Reviewer**\n\n"
            f"**Reviewer:** {getattr(request.current_user, 'username', 'QA')}\n"
            f"**Feedback:** {comments or 'Rejection during QA review.'}\n\n"
            f"PR closed to maintain a clean repository state for subsequent rework."
        )
        for target in all_targets:
            try:
                gh_service = GitHubService.from_app_config(target["repo_url"])
                gh_service.close_pr(target["repo_url"], target["pr_number"], comment=close_comment)
                logger.info(f"[QA] Successfully closed rejected GitHub PR #{target['pr_number']} ({target['repo_name']})")
            except Exception as gh_close_err:
                logger.warning(f"[QA] Failed to close rejected GitHub PR #{target['pr_number']} ({target['repo_name']}): {gh_close_err}")

        # Purge ChromaDB overlay so rejected changes do not linger
        try:
            from app.services.rag_service import RagService
            RagService.get_instance().purge_workflow_overlay(workflow_id=pr.workflow_id, story_id=story_id)
            logger.info(f"[QA] Purged overlay collection for rejected workflow {pr.workflow_id}, story {story_id}")
        except Exception as purge_err:
            logger.warning(f"[QA] Could not purge workflow overlay on rejection: {purge_err}")

    db.session.commit()


    # Log QA review
    review = QAReview(
        workflow_id=pr.workflow_id,
        pr_id=pr.id,
        story_id=story_id,
        reviewer_id=request.current_user.id,
        decision=decision,
        comments=comments,
        is_rework=(decision == 'rejected')
    )
    db.session.add(review)
    db.session.commit()

    # Post Jira comment
    try:
        from app.agents.comment_agent import CommentAgent
        from flask import current_app as _app
        comment_type = 'done' if decision == 'approved' else 'rework_triggered'
        step_c = None
        try:
            from app.models.workflow import WorkflowStep
            step_c = WorkflowStep(
                workflow_id=pr.workflow_id,
                step_type='Comment',
                agent_prompt=f'Post QA {decision} comment to Jira.',
                status='In Progress',
                loop_iteration=1
            )
            db.session.add(step_c)
            db.session.commit()
        except Exception:
            pass
        CommentAgent(db=db, config=_app.config).run({
            'story': story,
            'comment_type': comment_type,
            'new_status': new_status,
            'workflow_id': pr.workflow_id,
            'extra': {
                'pr_url': pr.pr_url or '#',
                'repo_name': pr.repo_name or 'Primary Repository',
                'secondary_pr_url': pr.secondary_pr_url,
                'secondary_repo_name': pr.secondary_repo_name or 'Secondary Repository',
                'qa_feedback': comments
            }
        }, workflow_id=pr.workflow_id)
    except Exception as e:
        logger.warning(f"QA decision comment failed: {e}")

    # Audit
    try:
        log = AuditLog(
            workflow_id=pr.workflow_id, story_id=story_id,
            user_id=request.current_user.id,
            event_type=f'qa_{decision}',
            event_data={'decision': decision, 'comments': comments, 'pr_id': pr.id},
            ip_address=request.remote_addr
        )
        db.session.add(log)
        db.session.commit()
    except Exception as e:
        logger.warning(f"Audit log failed: {e}")

    return api_response(200, True, "Success", {
        "message": f"QA decision '{decision}' recorded.",
        "story_id": story_id,
        "story_status": new_status,
        "pr_status": pr.pr_status,
        "merged_prs": merged_prs if decision == 'approved' else [],
        "is_rework": decision == 'rejected'
    })


@qa_bp.route('/<int:story_id>/rework', methods=['POST'])
@require_auth
@require_role(['Product Owner', 'Admin'])
def trigger_rework(story_id):
    """
    Trigger a rework run for a QA-rejected story.
    Reads QA comments and re-runs the orchestrator from Step 2.
    """
    story = Story.query.get_or_404(story_id)

    if story.status != 'TO-DO':
        return api_response(409, False, f"Story must be in TO-DO state to trigger rework (current: {story.status})")

    # Check QA rejections exist
    rejections = QAReview.query.filter_by(story_id=story_id, decision='rejected', is_rework=True).all()
    if not rejections:
        return api_response(404, False, "No QA rejection found for this story.")

    # Create a new workflow for the rework
    workflow = Workflow(
        story_id=story.id,
        title=story.title,          # clean title — no [REWORK] prefix
        workflow_type='rework',     # explicit type flag (replaces [REWORK] hack)
        requirements_doc=story.description,
        owner_id=request.current_user.id,
        status='Planning',
        current_agent='ReworkHandler'
    )
    db.session.add(workflow)
    db.session.commit()

    # Lock story status to IN-PROGRESS immediately to prevent concurrent duplicate reworks
    story.status = 'IN-PROGRESS'
    db.session.commit()

    # Run orchestrator (it will read QA feedback via ReworkHandler automatically)
    try:
        from app.agents.orchestrator import Orchestrator
        orchestrator = Orchestrator()
        result = orchestrator.run(
            workflow_id=workflow.id,
            triggered_by_user_id=request.current_user.id
        )
        return api_response(200, True, "Success", {
            "message": "Rework run complete.",
            "workflow_id": workflow.id,
            "status": result.get('status'),
            "pr_url": result.get('pr_url'),
            "success": result.get('success', False)
        }) if result.get('success') else 500
    except Exception as e:
        logger.exception(f"Rework orchestrator failed: {e}")
        try:
            from app.services.cleanup_service import CleanupService
            CleanupService.rollback_pipeline_run(
                workflow_id=workflow.id,
                story_id=story.id,
                failed_stage="Rework Orchestrator Crash",
                error_msg=str(e),
                context_story=story
            )
        except Exception as cleanup_err:
            logger.warning(f"CleanupService rollback on rework crash failed: {cleanup_err}")
            workflow.status = 'Failed'
            story.status = 'TO-DO'
            db.session.commit()
        return jsonify({"error": str(e), "workflow_id": workflow.id}), 500


@qa_bp.route('/<int:story_id>/resync', methods=['POST'])
@require_auth
@require_role(['QA Reviewer', 'Product Owner', 'Admin'])
def resync_story_branch(story_id):
    """
    On-demand Re-sync / Rebase endpoint (Option 1):
    Syncs the story's open feature branch with the latest base branch (e.g. main).
    """
    story = Story.query.get_or_404(story_id)
    pr = PullRequest.query.filter_by(story_id=story_id, pr_status='open').first()
    if not pr:
        return api_response(404, False, "No open PR found for this story.")

    from app.services.github_service import GitHubService
    from flask import current_app
    default_base_branch = current_app.config.get('GITHUB_DEFAULT_BASE_BRANCH', 'main')
    default_repo_url = current_app.config.get('GITHUB_BASE_URL', '')
    targets = _collect_pr_targets(pr, story, default_base_branch, default_repo_url)
    if not targets:
        targets = [{
            "key": "primary",
            "repo_name": pr.repo_name or "Primary Repository",
            "repo_url": default_repo_url,
            "branch_name": pr.branch_name,
            "base_branch": default_base_branch,
        }]

    sync_results = []
    all_succeeded = True
    for target in targets:
        gh_service = GitHubService.from_app_config(target["repo_url"])
        res = gh_service.sync_feature_branch_with_base(
            repo_url=target["repo_url"],
            branch_name=target["branch_name"],
            base_branch=target["base_branch"]
        )
        sync_results.append({
            "repo_name": target["repo_name"],
            "branch_name": target["branch_name"],
            "base_branch": target["base_branch"],
            "sync_result": res,
        })
        if not res.get("success"):
            all_succeeded = False

    status_code = 200 if all_succeeded else 409
    return jsonify({
        "story_id": story_id,
        "branch_name": pr.branch_name,
        "base_branch": targets[0]["base_branch"],
        "sync_result": sync_results[0]["sync_result"] if sync_results else {},
        "sync_results": sync_results,
    }), status_code

