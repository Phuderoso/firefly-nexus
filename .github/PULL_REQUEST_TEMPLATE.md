## Summary

<!-- What does this change, and why? -->

## Test plan

- [ ] `pytest -q`
- [ ] `ruff check` on the files changed in this pull request
- [ ] Tests use fakes and the mock transport; nothing sends live or contacts a real service

## Checklist

- [ ] Change is focused
- [ ] `CHANGELOG.md` updated under `[Unreleased]` when the change is user-facing
- [ ] `THREAT_MODEL.md` updated if this touches permissions, signing, the socket path, local MCP storage, or a network surface
- [ ] No secrets, tokens, real session ids, or private message text
