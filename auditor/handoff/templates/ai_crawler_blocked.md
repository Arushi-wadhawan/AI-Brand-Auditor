<!-- full: robots.txt lines -->
## Confirm
```bash
curl -s "$robots_url" | grep -i -A4 "^user-agent: *\($grep_pattern\)"
```
Current rules that block them:
$current_rules

## Fix
In `robots.txt`, add (or replace) a group for each agent:

```text
$robots_lines
```

A group that names an agent replaces the `User-agent: *` group for that agent, so it must repeat any Disallow lines that should still apply. $kept_note
