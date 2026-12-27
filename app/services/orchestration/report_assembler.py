from typing import Any, Dict


def assemble_report(
    repo_url: str,
    stage1: Dict[str, Any],
    stage2: Dict[str, Any],
) -> Dict[str, Any]:
    """기존 Spring Boot 백엔드가 기대하는 JSON 포맷으로 조립"""
    repo_name = repo_url.rstrip("/").split("/")[-1]
    if repo_name.endswith(".git"):
        repo_name = repo_name[:-4]

    main_section = {
        "overview": stage2.get("overview", {}),
        "projectInfo": stage2.get("projectInfo", {}),
        "keyImplementations": stage1.get("keyImplementations", []),
        "aiEvaluation": stage2.get("aiEvaluation", []),
        "recommendations": stage2.get("recommendations", []),
    }

    # 프로젝트명 기본 보정
    if not main_section["projectInfo"].get("projectName"):
        main_section["projectInfo"]["projectName"] = repo_name

    detail_section = {
        "reportTitle": repo_name,
        "reportSubtitle": "프로젝트 상세 분석 리포트",
        "projectOverview": stage2.get("projectOverview", {}),
        "implementedFeatures": stage1.get("implementedFeatures", []),
        "projectSummary": stage1.get("projectSummary", {}),
        "codeInsights": stage1.get("codeInsights", []),
        "migrationMeta": stage1.get("migrationMeta", {}),
        "infraAndDevOps": stage1.get("infraAndDevOps", {}),
        "improvements": stage2.get("improvements", []),
        "nextSteps": stage2.get("nextSteps", []),
    }

    return {
        "techstacks": stage1.get("techstacks", []),
        "main": main_section,
        "detail": detail_section,
    }
