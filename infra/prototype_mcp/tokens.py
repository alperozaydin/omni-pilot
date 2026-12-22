"""PROTOTYPE, throwaway. new <name>: make a token, copy it, store its fingerprint. remove <name>: delete it.

Run with: uv run --no-project --with boto3 python tokens.py new claude
The token goes to the clipboard and .tokens/<name> (gitignored, for measure.py). It is never printed.
"""

import hashlib
import secrets
import subprocess
import sys
from pathlib import Path

import boto3

action, name = sys.argv[1:]
ssm = boto3.client("ssm", region_name="eu-central-1")
parameter = f"/omni-pilot-mcp-prototype/tokens/{name}"
file = Path(__file__).parent / ".tokens" / name

if action == "new":
    token = secrets.token_urlsafe(32)
    ssm.put_parameter(
        Name=parameter, Value=hashlib.sha256(token.encode()).hexdigest(), Type="SecureString", Overwrite=True
    )
    file.parent.mkdir(mode=0o700, exist_ok=True)
    file.touch(mode=0o600)
    file.write_text(token)
    subprocess.run(["pbcopy"], input=token.encode(), check=True)
    print(f"New token for {name} is on the clipboard. The server accepts it within 5 minutes.")
elif action == "remove":
    ssm.delete_parameter(Name=parameter)
    file.unlink(missing_ok=True)
    print(f"Removed {name}. The server refuses its token within 5 minutes.")
else:
    sys.exit("Use: tokens.py new|remove <name>")
