<!-- short -->
## Confirm
```bash
curl -s "$sitemap_url" | grep -c "<loc>"
curl -s "$sitemap_url" | grep -c "$first_missing"
```

## Fix
$change
