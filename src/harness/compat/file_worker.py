"""Published Python aliases for the canonical document execution service."""

import subprocess as subprocess
from harness.files.execution import DocumentExecution, render_text

legacy_text = render_text


class FileExecution(DocumentExecution):
    """Adapt the published constructor; execution belongs to harness.files."""

    def __init__(self, server, name, arguments, workspace):
        super().__init__(name, arguments, workspace)
