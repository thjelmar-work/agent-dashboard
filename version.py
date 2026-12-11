"""The app's version and where its updates come from.

To publish an update: raise __version__, run windows\\release.py, and teammates' copies offer it the next
time they check. UPDATE_REPO is the GitHub repository ("owner/name") whose Releases carry AgentDashboard.exe.
Leave it empty to turn update checks off.
"""
__version__ = "1.0.10"
UPDATE_REPO = "thjelmar-work/agent-dashboard"
ASSET_NAME = "AgentDashboard.exe"
