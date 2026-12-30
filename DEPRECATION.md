# Deprecation policy

## What this covers

The public interface of Firefly Nexus: command-line commands and flags, MCP tool names and their inputs and outputs, documented environment variables, and documented file and message formats.

## How we deprecate

1. We mark the feature as deprecated in the changelog and in its documentation, and name the replacement.
2. Where practical, using it prints a warning.
3. The feature keeps working for at least one minor release after the notice.
4. Removal is announced in the changelog of the release that removes it.

## Exceptions

We may change or remove a feature without notice to fix a security vulnerability, to stop data loss, or when an external service it depends on changes or shuts down. We explain the reason in the changelog.

## Before 1.0

While Firefly Nexus is in 0.x, minor releases may include breaking changes. We still follow the steps above whenever we can, and we list every breaking change in the changelog.

## Plugin versions

Each plugin release pins one server version. A change in the server reaches plugin users only through a new plugin release.

## Questions

Open an issue. For security-related questions, follow [SECURITY.md](SECURITY.md).
