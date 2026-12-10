<!-- full: where to put the price in HTML text -->
## Confirm
Prints any price written in the served HTML (no output means none):
```bash
$curl_lines
```
$pages

## Fix
Render the price as text in the HTML the server sends, next to the product name and in the same currency format buyers see:

```html
<h1>Product name</h1>
<p class="price"><span>$example_price</span></p>
```

Keep it as text, not in an image, and not only inside JSON-LD or meta tags. If prices vary by variant, show the range ("from ...") and each variant's price next to its option. Sizes and other specifications (ml, g, cm, GB) belong in text the same way.
