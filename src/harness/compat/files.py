"""File operations participate in the same runtime evidence lifecycle."""

class FileAdapter:
    def __init__(self, bridge, observation_recorder=None, workspace=None):
        self.bridge, self.observation_recorder, self.workspace = bridge, observation_recorder, workspace

    def call(self, name, arguments):
        return self.bridge._invoke(name, arguments, file_workspace=self.workspace,
            observation_recorder=self.observation_recorder)
