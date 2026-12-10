<!-- full: CDN/WAF rule to allow verified AI bots -->
## Confirm
Each line prints the HTTP status the site returns to that agent (blocked: 403, 429 or 503, or 200 with a challenge page):
```bash
$curl_lines
```
What the audit saw:
$responses

## Fix
The block comes from the firewall, CDN or bot-protection layer, not from robots.txt. Allow these agents there:

- **Cloudflare:** under Security → Bots and AI Crawl Control, check that these agents are not blocked (Cloudflare can block AI crawlers by default), allow verified bots, and look in Security → WAF custom rules for a rule matching their user agents. A skip rule for them can use `(cf.client.bot) and ($ua_tokens)`.
- **Other CDNs or WAFs** (Akamai, Fastly, AWS WAF, Imperva, DataDome): add an allow rule for these user agents, limited to the IP ranges each provider publishes in its crawler documentation, so impostors using the same user agent stay blocked.

Pages tested:
$pages

Note: this audit sends the agents' user-agent strings from its own IP address. A rule that allows the agents by verified IP may already let the real crawlers through; check the firewall logs for their requests before changing anything.
