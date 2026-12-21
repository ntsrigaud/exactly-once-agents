## 2. Write `.agents/config.json`

Substitute all gathered values into `.agents/config.json`, replacing `{{TOKEN}}` placeholders while preserving `template_version`.

Validate the resulting JSON is well-formed:
```bash
python3 -m json.tool .agents/config.json > /dev/null
```

Then, in a Claude Code project, offer the opt-in sandbox network allowlist for the shell of write roles (`setup` Section 11), and skip it unless the user asks for it.
