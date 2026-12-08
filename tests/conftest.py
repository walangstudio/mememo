import os
import tempfile

# Anything that outlives a test's own home must land here, never in the developer's ~/.mememo.
os.environ["MEMEMO_HOME"] = tempfile.mkdtemp(prefix="mememo-tests-")
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(os.environ["MEMEMO_HOME"], "claude")
