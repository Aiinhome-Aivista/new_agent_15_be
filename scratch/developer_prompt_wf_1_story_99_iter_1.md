# 🚀 DEVAA Developer Agent — LLM Input Context
- **Generated At**: 2026-12-01 12:04:41 (IST)
- **Workflow ID**: #1
- **Story ID**: #99 (Add POST route)
- **Iteration**: 1
- **Total Prompt Characters**: 4251 chars (~1062 tokens)

---

## 📋 Story Details
- **Title**: Add POST route
- **Description**:
Add POST /api/tasks

- **Acceptance Criteria**:
AC1: Keep GET /api/tasks

---

## 🎯 Target Repositories
- taskflow-backend

---

## 🗺️ Implementation Map (from RepoAnalysisAgent)
- **Context Summary**:
Update task routes

- **Files to Modify**:
```json
[
  {
    "file": "app/routes/task_routes.py",
    "target_repo": "taskflow-backend",
    "action": "modify"
  }
]
```

- **Patterns to Follow**:
```json
[]
```

- **Implementation Notes**:


---

## 🧠 Existing Repository Code Context (ChromaDB Hybrid RAG)
REPOSITORY TREE & API/EXPORT CONTRACTS:
### Repository Structure & Contracts: `taskflow-backend`

FULL CURRENT TARGET FILES (READ DIRECTLY FROM WORKSPACE — PRESERVE ALL UNRELATED EXISTING CODE):
--- FULL FILE: [taskflow-backend] app/routes/task_routes.py ---
from flask import Blueprint
task_bp = Blueprint('tasks', __name__, url_prefix='/api/tasks')

@task_bp.route('', methods=['GET'])
def get_tasks():
    return []

def existing_helper():
    return True

---

## 📎 Reference Sources (Jira Attachments, Git Links, KB)
_No external reference sources retrieved._

---

## 🔄 QA Rejection Feedback (Rework Cycle)
_None (First-pass implementation)._

---

## 📜 Full Raw Prompt Sent to LLM
```text
You are a senior full-stack software engineer.
Implement the required changes for the following story adhering strictly to the architecture and patterns of the repository.

STORY:
Title: Add POST route
Description: Add POST /api/tasks
Acceptance Criteria: AC1: Keep GET /api/tasks

TARGET REPOSITORIES:
- taskflow-backend

IMPLEMENTATION MAP:
Context: Update task routes
Files to Modify: [{'file': 'app/routes/task_routes.py', 'target_repo': 'taskflow-backend', 'action': 'modify'}]
Patterns to Follow: []
Implementation Notes: 

REPOSITORY TREE & API/EXPORT CONTRACTS:
### Repository Structure & Contracts: `taskflow-backend`

FULL CURRENT TARGET FILES (READ DIRECTLY FROM WORKSPACE — PRESERVE ALL UNRELATED EXISTING CODE):
--- FULL FILE: [taskflow-backend] app/routes/task_routes.py ---
from flask import Blueprint
task_bp = Blueprint('tasks', __name__, url_prefix='/api/tasks')

@task_bp.route('', methods=['GET'])
def get_tasks():
    return []

def existing_helper():
    return True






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
{
  "summary": "Global summary of all changes made across the entire story and technical rationale",
  "pr_descriptions": {
    "devaa_expense_fe": "Detailed PR description explaining EXACTLY what was changed in the frontend repo, why, and how it addresses the AC.",
    "devaa_expense_be": "Detailed PR description explaining EXACTLY what was changed in the backend repo, why, and how it addresses the AC."
  },
  "changes": [
    {
      "target_repo": "repo-name-here",
      "file": "path/to/file.py",
      "action": "create|modify|delete",
      "description": "Clear explanation of what was changed and WHY it was changed",
      "code_snippet": "Key diff or function modified",
      "full_content": "The COMPLETE working source code of the entire file",
      "satisfies_criteria": ["criterion 1", "criterion 2"]
    }
  ],
  "total_files_changed": 2,
  "ready_for_validation": true
}

Respond ONLY with the JSON object.
```
