class TestRunnerTool:
    def validate(self, inputs):
        command = inputs.get("command", "python -m pytest")
        return isinstance(command, str) and bool(command.strip())

    def execute(
        self,
        project_id,
        inputs,
        project_path=None,
    ):
        from .terminal import TerminalTool

        command = inputs.get(
            "command",
            "python -m pytest",
        )

        return TerminalTool().execute(
            project_id,
            {"command": command},
            project_path=project_path,
        )
