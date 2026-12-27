"""Spring과 웹이 읽는 리포트 응답 형식."""

REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "techstacks": {"type": "array", "items": {"type": "string"}},
        "main": {
            "type": "object",
            "properties": {
                "overview": {
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string"},
                        "mainTech": {"type": "string"},
                        "capabilities": {"type": "array", "items": {"type": "string"}},
                        "scale": {"type": "string"},
                    },
                    "required": ["summary", "mainTech", "capabilities", "scale"],
                },
                "projectInfo": {
                    "type": "object",
                    "properties": {
                        "projectName": {"type": "string"},
                        "techStack": {"type": "array", "items": {"type": "string"}},
                        "scale": {"type": "string"},
                    },
                    "required": ["projectName", "techStack", "scale"],
                },
                "keyImplementations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "capabilities": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["title", "description", "capabilities"],
                    },
                },
                "aiEvaluation": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "details": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["title", "details"],
                    },
                },
                "recommendations": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["overview", "projectInfo", "keyImplementations", "aiEvaluation", "recommendations"],
        },
        "detail": {
            "type": "object",
            "properties": {
                "reportTitle": {"type": "string"},
                "reportSubtitle": {"type": "string"},
                "projectOverview": {
                    "type": "object",
                    "properties": {
                        "purpose": {"type": "string"},
                        "techStack": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string"},
                                    "content": {"type": "string"},
                                },
                                "required": ["title", "content"],
                            },
                        },
                        "projectScale": {
                            "type": "object",
                            "properties": {
                                "mainCodeFiles": {"type": "number"},
                                "totalCodeLines": {"type": "number"},
                                "developmentPeriod": {"type": "string"},
                                "architecturePattern": {"type": "string"},
                            },
                            "required": ["mainCodeFiles", "totalCodeLines", "developmentPeriod", "architecturePattern"],
                        },
                    },
                    "required": ["purpose", "techStack", "projectScale"],
                },
                "implementedFeatures": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "category": {"type": "string"},
                            "categoryNumber": {"type": "number"},
                            "features": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "name": {"type": "string"},
                                        "implementation": {"type": "array", "items": {"type": "string"}},
                                        "codeLocation": {"type": "array", "items": {"type": "string"}},
                                        "details": {"type": "array", "items": {"type": "string"}},
                                    },
                                    "required": ["name", "implementation", "codeLocation", "details"],
                                },
                            },
                        },
                        "required": ["category", "categoryNumber", "features"],
                    },
                },
                "projectSummary": {
                    "type": "object",
                    "properties": {
                        "implemented": {"type": "array", "items": {"type": "string"}},
                        "notImplemented": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["implemented", "notImplemented"],
                },
                "codeInsights": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "number": {"type": "number"},
                            "title": {"type": "string"},
                            "points": {"type": "array", "items": {"type": "string"}},
                            "codeLocation": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["number", "title", "points", "codeLocation"],
                    },
                },
                "improvements": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "number": {"type": "number"},
                            "title": {"type": "string"},
                            "currentState": {"type": "array", "items": {"type": "string"}},
                            "suggestions": {"type": "array", "items": {"type": "string"}},
                            "keywords": {"type": "string"},
                        },
                        "required": ["number", "title", "currentState", "suggestions", "keywords"],
                    },
                },
                "nextSteps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "number": {"type": "number"},
                            "title": {"type": "string"},
                            "description": {"type": "array", "items": {"type": "string"}},
                            "recommendKeyword": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["number", "title", "description", "recommendKeyword"],
                    },
                },
            },
            "required": ["reportTitle", "reportSubtitle", "projectOverview", "implementedFeatures", "projectSummary", "codeInsights", "improvements", "nextSteps"],
        },
    },
    "required": ["techstacks", "main", "detail"],
}
