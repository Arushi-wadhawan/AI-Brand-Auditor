<!-- short -->
## Confirm
```bash
$curl_lines
```

## Fix
$pages

Add a visible byline and date, and the same values in the Article JSON-LD:

```html
<p class="byline">By <a rel="author" href="/authors/REPLACE">REPLACE: author name</a> ·
  Updated <time datetime="REPLACE: YYYY-MM-DD">REPLACE: date as shown</time></p>
```
