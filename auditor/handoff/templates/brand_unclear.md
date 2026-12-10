<!-- short, with LLM draft summary -->
## Confirm
Read the home page's opening text and the about page: do they say $missing in plain words?
```bash
curl -s "$home" | grep -o "<h1[^>]*>.*</h1>"
```
What the site does state:
$known

## Fix
Add one or two sentences near the top of the home page and on the about page stating $missing. A starting point:

$draft
