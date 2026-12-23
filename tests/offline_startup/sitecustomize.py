"""Python runs this at startup when a test puts this directory on PYTHONPATH.

A test that writes its own `sitecustomize.py` shadows this one, so it must
`import offline_install` itself.
"""

import offline_install
