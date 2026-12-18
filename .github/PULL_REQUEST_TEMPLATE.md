## Summary
<!-- Briefly describe what this PR changes and why. -->

## Type of Change
- [ ] Feature
- [ ] Bug fix
- [ ] Documentation
- [ ] Security / Hardening
- [ ] Refactor / Chore

## Checklist
- [ ] `pytest backend/tests -v` passes locally
- [ ] New/changed DB models include an Alembic migration tested with `alembic upgrade head`
- [ ] No secrets, `.env`, `.db`, or `media_store/` files are committed
- [ ] Channel integrations follow the Channel Adapter Pattern
