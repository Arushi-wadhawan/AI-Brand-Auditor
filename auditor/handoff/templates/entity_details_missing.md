<!-- short -->
## Confirm
```bash
curl -s "$home" | grep -o '"sameAs"\|"address"\|"PostalAddress"'
```

## Fix
Missing: $missing. $social_note Add them to the Organization JSON-LD on the home page (merge with any existing block), and show the address on the contact or about page as text:

```html
$block
```
