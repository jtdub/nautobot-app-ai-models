# v1.3 Release Notes

This document describes all new features and changes in the release. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Release Overview

- Major features or milestones
- Changes to compatibility with Nautobot and/or other apps, libraries etc.

<!-- towncrier release notes start -->

## [v1.3.1 (2026-12-03)](https://github.com/jtdub/nautobot-app-ai-models/releases/tag/v1.3.1)

### Added

- [#24](https://github.com/jtdub/nautobot-app-ai-models/issues/24) - Added the External Integration Headers to each chat model that an agent uses, so a provider such as OpenCode Go gets its required header.

### Changed

- [#24](https://github.com/jtdub/nautobot-app-ai-models/issues/24) - Changed each agent chat call to also send the Headers that an External Integration already has for model discovery.

### Dependencies

- [#24](https://github.com/jtdub/nautobot-app-ai-models/issues/24) - Changed the `agents` and `all` extras to require the `anthropic` package 2.0 or later, below 3.0.

### Documentation

- [#28](https://github.com/jtdub/nautobot-app-ai-models/issues/28) - Changed the user guide, the model pages, the administrator and developer guides, and the README to plainer text that describes the same features.

### Housekeeping

- [#26](https://github.com/jtdub/nautobot-app-ai-models/issues/26) - Fixed the AI Tool API update test, so it passes against Nautobot releases that skip unchanged saves in the change log.

## [v1.3.0 (2026-11-29)](https://github.com/jtdub/nautobot-app-ai-models/releases/tag/v1.3.0)

### Added

- [#13](https://github.com/jtdub/nautobot-app-ai-models/issues/13) - Added MCP Prompt and MCP Resource as targets an agent can bind, beside the MCP Tool and the AI Tool. A binding names one of the four, and the API returns which kind via `mcp_kind`.
- [#14](https://github.com/jtdub/nautobot-app-ai-models/issues/14) - Added AI Agent Fallback: an ordered list of backup chat models an agent moves to when its primary model fails. The built agent tries the next model on its own, and the usage record names the model that answered.
- [#15](https://github.com/jtdub/nautobot-app-ai-models/issues/15) - Added AI Usage Budget: a permitted spend for one agent, model, or tenant over a day, week, or month. The app reports the spend for the current period beside the limit, and a consuming app can read `exceeded_budgets()` before a call.
- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - Added MCP Resources and MCP Prompts under AI Tools. An MCP server advertises three things, and only tools had a page.
- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - Added AI Tool Approvals under AI Tools, where you record that a person accepted what a tool binding offers. The record stops answering as soon as the definition moves.
- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - Added Usage under AI Tools. Post to /api/plugins/ai-models/ai-usage-records/ after a run, and the app freezes the cost at the price of the day.
- [#20](https://github.com/jtdub/nautobot-app-ai-models/issues/20) - Added the takes_user option to register_ai_tool. The tool then gets the user of the agent, and the model does not see it.

### Changed

- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - The MCP Server Discovery job now reads resources and prompts as well as tools, and its result names a count for each. It asks for a list only when the server said it has one.
- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - An AI Agent now refuses to save when its model has Supports tools set to no and the agent has tools or subagents bound to it. That field is new on AI Model, beside Context window and Max output tokens.
- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - The Prune Agent Threads job now deletes the usage records of every expired thread, whether or not you ask it to delete the thread rows.

### Fixed

- [#16](https://github.com/jtdub/nautobot-app-ai-models/issues/16) - The generate_nautobot_ai_models_test_data command no longer fails on --flush when an agent is bound to an MCP tool.
- [#20](https://github.com/jtdub/nautobot-app-ai-models/issues/20) - Fixed the error on the Notes page of an AI Usage Record under Nautobot 3.2.8. A usage record has no notes, so the page is gone.
