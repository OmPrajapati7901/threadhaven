
> **Threadhaven overrides (take precedence over the text below):**
> - Single user on localhost: treat model output and fetched content as untrusted.

# Security Guidelines

## Mandatory Security Checks

Before ANY commit:
- [ ] No hardcoded secrets (API keys, passwords, tokens)
- [ ] All user inputs validated
- [ ] SQL injection prevention (parameterized queries)
- [ ] XSS prevention (sanitized HTML)
- [ ] CSRF protection enabled
- [ ] Authentication/authorization verified
- [ ] Rate limiting on the auth endpoints (single user on localhost)
- [ ] Error messages don't leak sensitive data

## Secret Management

- NEVER hardcode secrets in source code
- For now every secret lives in the git-ignored `.env` (ADR-0006; no Keychain, the plan section 9
  vault comes later): `THREADHAVEN_*` settings typed `SecretStr`. The app's entry point loads
  `.env`, never other code
- Never put secrets in prompts, logs or events
- Rotate any secrets that may have been exposed

## Security Response Protocol

If security issue found:
1. STOP immediately
2. Use **security-reviewer** agent
3. Fix CRITICAL issues before continuing
4. Rotate any exposed secrets
5. Review entire codebase for similar issues
