import subprocess


class GitTool:
    ALLOWED = {
        "status",
        "diff",
        "log",
    }

    def validate(self, inputs):
        return inputs.get("action") in self.ALLOWED

    def execute(
        self,
        project_id,
        inputs,
        project_path=None,
    ):
        action = inputs.get("action")

        if not self.validate(inputs):
            return {
                "success": False,
                "error": "Git action is not allowed",
            }

        try:
            import os as _os
            # Bounded, pager-free commands; never run in an unknown CWD.
            argv = ["git", "--no-pager", action]
            if action == "log":
                argv += ["--max-count=30", "--oneline"]
            if action == "diff":
                argv += ["--no-color", "--stat"]
            result = subprocess.run(
                argv,
                cwd=project_path or _os.getcwd(),
                capture_output=True,
                text=True,
                timeout=30,
            )

            return {
                "success": result.returncode == 0,
                "output": result.stdout[-8000:],
                "error": result.stderr[-2000:] if result.returncode != 0 else "",
            }

        except Exception as exc:
            return {
                "success": False,
                "error": str(exc),
            }
