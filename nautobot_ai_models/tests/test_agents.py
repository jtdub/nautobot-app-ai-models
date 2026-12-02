"""Test the agent builder.

The builder claims that it assembles and does not run. These tests make that claim checkable:
they build agents and assert that nothing was called.

The test classes with `@skipUnless(LANGCHAIN_INSTALLED, ...)` need LangChain installed, and they
skip without it. Each other test either reads a function that does not touch it, or asserts the
refusal a deployment without the extra gets.
"""

import ast
import importlib.util
import uuid
from decimal import Decimal
from pathlib import Path
from unittest import mock, skipUnless

from django.core.exceptions import ImproperlyConfigured
from nautobot.apps.testing import TestCase
from nautobot.extras.models import ExternalIntegration, Job

from nautobot_ai_models import tools
from nautobot_ai_models.choices import AIProviderTypeChoices, AIToolKindChoices, MCPTransportChoices
from nautobot_ai_models.models import (
    AIAgent,
    AIAgentFallback,
    AIAgentTool,
    AIModel,
    AIProvider,
    AITool,
    MCPPrompt,
    MCPResource,
)
from nautobot_ai_models.services import agents
from nautobot_ai_models.tests import fixtures
from nautobot_ai_models.tests.scaffolding import EmptyRegistryMixin, passthrough_tool, spare_agent

SERVICE_PATH = Path(agents.__file__)

LANGCHAIN_INSTALLED = importlib.util.find_spec("langchain_core") is not None


def own_body_nodes(node):
    """Yield every node under `node` that is not inside a function nested in it.

    `ast.walk` descends into a nested function, so it credits an inner call to the outer function
    as well. This does not.

    Args:
        node: The AST node to read.

    Yields:
        The nodes in this node's own body.
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield child
        yield from own_body_nodes(child)


class BuildingRunsNothingTest(TestCase):
    """Rule G1: `build_agent()` opens no socket, writes no row and calls no model."""

    def test_only_the_subagent_wrapper_calls_anything(self):
        """One `invoke` in the module, and it sits inside a function the supervisor calls later.

        This test reads the source instead of an assertion at run time. The point is that no code path
        reaches a model, and a run-time assertion covers only the paths a test takes.
        """
        tree = ast.parse(SERVICE_PATH.read_text(encoding="utf-8"), filename=str(SERVICE_PATH))
        callers = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("invoke", "ainvoke", "stream", "astream")
        ]
        self.assertEqual(len(callers), 1, "Only the subagent wrapper may call a model.")

        wrappers = [
            node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "call_specialist"
        ]
        self.assertEqual(len(wrappers), 1)
        self.assertIn(callers[0], list(ast.walk(wrappers[0])), "The one call must be inside the wrapper.")

    def test_building_writes_nothing(self):
        """A build of an agent is a read. A build that wrote a row would be a build with a history.

        One function may write, and this test names it. `_start_or_submit` runs when a model calls a
        Job tool, which is a run and not a build. It creates a ScheduledJob to ask whether an approval
        workflow applies, which is the only way to ask, and deletes it again when none does. This test
        reads the source, so the claim covers every path.
        """
        tree = ast.parse(SERVICE_PATH.read_text(encoding="utf-8"), filename=str(SERVICE_PATH))
        writes = {"create", "get_or_create", "update_or_create", "bulk_create", "update", "save", "delete"}
        allowed = "_start_or_submit"

        at_run_time = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == allowed:
                at_run_time = set(ast.walk(node))

        offenders = [
            f"line {node.lineno} calls .{node.func.attr}()"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in writes
            and node not in at_run_time
        ]
        self.assertEqual(offenders, [], "The builder writes nothing. Offending lines: " + ", ".join(offenders))
        self.assertTrue(at_run_time, f"{allowed} is gone; this test now permits nothing and proves less.")

    def test_the_one_writing_function_is_only_reached_when_a_tool_is_called(self):
        """`_start_or_submit` is what the guard above excuses, so where it is called from matters."""
        tree = ast.parse(SERVICE_PATH.read_text(encoding="utf-8"), filename=str(SERVICE_PATH))
        callers = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(
                isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name) and inner.func.id == "_start_or_submit"
                for inner in own_body_nodes(node)
            )
        ]

        self.assertEqual(callers, ["start_job"], "Only the Job tool's own body may reach it.")

    def test_langchain_is_imported_lazily(self):
        """Rule G2. A module-level import would make the extra mandatory for every deployment."""
        tree = ast.parse(SERVICE_PATH.read_text(encoding="utf-8"), filename=str(SERVICE_PATH))
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                name = getattr(node, "module", "") or ""
                names = [alias.name for alias in node.names]
                self.assertFalse(
                    name.startswith("lang") or any(alias.startswith("lang") for alias in names),
                    f"line {node.lineno} imports LangChain at module level",
                )


class WireNameTest(TestCase):
    """Rule G5: one name, one tool, within one agent."""

    @classmethod
    def setUpTestData(cls):
        """Create an agent with tools bound from both sources."""
        fixtures.create_aiagenttool()

    def test_the_binding_decides_the_name(self):
        """Rule G4. An override is what an operator has to fix a badly-read name with."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        names = agents.named_bindings(agent)
        self.assertIn("find_device", names)

    def test_two_sources_sharing_a_name_are_separated(self):
        """A model offered two tools of one name has no way to say which it meant."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        binding = AIAgentTool.objects.filter(agent=agent, mcp_tool__isnull=False).first()
        clash = AITool.objects.exclude(agent_bindings__agent=agent).first()
        AIAgentTool.objects.create(agent=agent, ai_tool=clash, name_override=binding.mcp_tool.name)

        names = agents.named_bindings(agent)

        self.assertIn(f"{binding.mcp_tool.name}_2", names)

    def test_an_unusable_character_is_replaced(self):
        """A wire name is what goes into a tool schema, and not every string is one."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        binding = AIAgentTool.objects.filter(agent=agent).first()
        binding.name_override = "get device/status"
        binding.save()

        self.assertIn("get_device_status", agents.named_bindings(agent))

    def test_a_disabled_tool_is_not_offered(self):
        """A model that is never told about a tool cannot ask for it."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        before = len(agents.tool_bindings(agent))
        AITool.objects.filter(name="lookup_device").update(enabled=False)

        self.assertEqual(len(agents.tool_bindings(agent)), before - 1)


class MCPBindingsTest(TestCase):
    """Rule G7: this module builds no MCP tool, and says which ones a caller has to build."""

    @classmethod
    def setUpTestData(cls):
        """Create an agent with tools bound from both sources."""
        fixtures.create_aiagenttool()

    def test_mcp_bindings_are_handed_back_rather_than_built(self):
        """Calling one needs a gate this app does not own."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        bindings = agents.mcp_bindings(agent)

        self.assertTrue(bindings)
        for binding in bindings.values():
            self.assertIsNotNone(binding.mcp_tool_id)

    def test_the_names_match_the_ones_the_builder_allocated(self):
        """Otherwise a caller's tool and the builder's could collide under one agent."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        allocated = agents.named_bindings(agent)

        for name, binding in agents.mcp_bindings(agent).items():
            self.assertEqual(allocated[name], binding)

    def test_a_transport_that_cannot_be_reached_is_refused(self):
        """The registry catalogs `sse` and `stdio`. Nautobot reaches neither."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        binding = AIAgentTool.objects.filter(agent=agent, mcp_tool__isnull=False).first()
        server = binding.mcp_tool.mcp_server
        server.transport = MCPTransportChoices.TYPE_STDIO
        server.save()

        with self.assertRaises(agents.AgentBuildError) as raised:
            agents.mcp_bindings(agent)
        self.assertIn("stdio", str(raised.exception))

    def test_prompt_and_resource_bindings_are_returned_with_the_tools(self):
        """A prompt or a resource is another MCP kind the consuming app has to build."""
        agent = AIAgent.objects.get(name="Test Skills Agent")
        fixtures.create_mcpprompt()
        fixtures.create_mcpresource()
        AIAgentTool.objects.create(agent=agent, mcp_prompt=MCPPrompt.objects.first())
        AIAgentTool.objects.create(agent=agent, mcp_resource=MCPResource.objects.first())

        bindings = agents.mcp_bindings(agent)
        self.assertEqual({binding.mcp_kind for binding in bindings.values()}, {"prompt", "resource"})
        for binding in bindings.values():
            self.assertIsNotNone(binding.target.mcp_server_id)

    def test_resolve_tools_leaves_out_every_mcp_kind(self):
        """A prompt or resource binding is skipped, never crashed on."""
        agent = AIAgent.objects.get(name="Test Skills Agent")
        fixtures.create_mcpprompt()
        fixtures.create_mcpresource()
        AIAgentTool.objects.create(agent=agent, mcp_prompt=MCPPrompt.objects.first())
        AIAgentTool.objects.create(agent=agent, mcp_resource=MCPResource.objects.first())

        def tool(name, description=None):  # pylint: disable=unused-argument
            return lambda func: func

        with mock.patch.object(agents, "require_langchain", return_value=(None, tool)):
            self.assertEqual(agents.resolve_tools(agent), [])


class FallbackModelsTest(TestCase):
    """A built agent moves to a fallback model when the primary fails."""

    @classmethod
    def setUpTestData(cls):
        """Create an agent with one fallback binding and one spare chat model."""
        fixtures.create_aiagent()
        agent = AIAgent.objects.get(name="Test Supervisor")
        fallback = AIModel.objects.exclude(pk=agent.model_id).filter(kind="chat").first()
        AIAgentFallback.objects.create(agent=agent, model=fallback)
        cls.spare = AIModel.objects.create(
            provider=fallback.provider,
            name="Test Fallback Spare",
            description="A second fallback for the order test.",
            kind="chat",
        )

    def test_fallback_models_return_the_available_bindings_in_weight_order(self):
        """Lower weight comes first, the same rule as every other binding."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        first = AIAgentFallback.objects.first()
        second = AIAgentFallback.objects.create(agent=agent, model=self.spare, weight=50)

        self.assertEqual([binding.pk for binding in agents.fallback_models(agent)], [second.pk, first.pk])

    def test_fallback_models_skip_an_unavailable_binding(self):
        """A disabled model is left out, as `tool_bindings` leaves out a disabled tool."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        binding = AIAgentFallback.objects.first()
        binding.model.enabled = False
        binding.model.save()

        self.assertEqual(agents.fallback_models(agent), [])

    def test_generation_overrides_prefer_the_agent_tuning_else_the_model(self):
        """A fallback gets the agent's own values, not the primary model's."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        fallback = AIAgentFallback.objects.first().model
        agent.temperature = Decimal("0.40")
        agent.num_predict = 99

        self.assertEqual(
            agents._generation_overrides(fallback, agent),  # pylint: disable=protected-access
            {"temperature": 0.4, "max_tokens": 99},
        )

        agent.temperature = None
        agent.num_predict = None
        fallback.temperature = Decimal("0.70")
        fallback.num_predict = 42
        fallback.save()

        self.assertEqual(
            agents._generation_overrides(fallback, agent),  # pylint: disable=protected-access
            {"temperature": 0.7, "max_tokens": 42},
        )

    def test_build_agent_passes_the_fallback_middleware(self):
        """The primary stays as `model=`, and the fallbacks ride in the middleware."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        captured = {}
        primary_client = mock.Mock()
        fallback_client = mock.Mock()

        def fake_create_agent(**kwargs):
            captured.update(kwargs)
            return "agent"

        def fake_chat_model_for(model, **kwargs):
            if model == agent.model:
                return primary_client
            return fallback_client

        with mock.patch.object(agents, "require_langchain", return_value=(fake_create_agent, mock.Mock())):
            with mock.patch.object(agents, "chat_model_for", side_effect=fake_chat_model_for):
                agents.build_agent(agent)

        self.assertIs(captured["model"], primary_client)
        self.assertEqual(len(captured["middleware"]), 1)
        self.assertEqual(captured["middleware"][0].models, [fallback_client])

    def test_build_agent_passes_no_middleware_without_fallbacks(self):
        """An agent with no fallbacks builds exactly as before."""
        agent = AIAgent.objects.get(name="Test Skills Agent")
        captured = {}
        primary_client = mock.Mock()

        def fake_create_agent(**kwargs):
            captured.update(kwargs)
            return "agent"

        with mock.patch.object(agents, "require_langchain", return_value=(fake_create_agent, mock.Mock())):
            with mock.patch.object(agents, "chat_model_for", return_value=primary_client):
                agents.build_agent(agent)

        self.assertEqual(captured["middleware"], ())
        self.assertIs(captured["model"], primary_client)


class RefusalTest(TestCase):
    """Rule G3, and the refusals that come before anything is assembled."""

    @classmethod
    def setUpTestData(cls):
        """Create an agent to disable pieces of."""
        fixtures.create_aiagent()

    def test_a_disabled_agent_is_refused(self):
        """Nothing is built, so nothing could have run."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        agent.enabled = False
        agent.save()

        with self.assertRaises(agents.AgentBuildError):
            agents.build_agent(agent)

    def test_a_disabled_model_is_refused(self):
        """The same check `AIModel.is_available` describes, made before the build."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        agent.model.enabled = False
        agent.model.save()

        with self.assertRaises(agents.AgentBuildError):
            agents.build_agent(agent)

    def test_a_disabled_provider_is_refused(self):
        """A disabled provider takes every agent on it out of service."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        agent.model.provider.enabled = False
        agent.model.provider.save()

        with self.assertRaises(agents.AgentBuildError):
            agents.build_agent(agent)

    def test_a_missing_extra_is_a_plain_configuration_error(self):
        """A deployment without LangChain gets a sentence naming the extra, not an ImportError."""
        with mock.patch.dict("sys.modules", {"langchain": None, "langchain.agents": None}):
            with self.assertRaises(ImproperlyConfigured) as raised:
                agents.require_langchain()
        self.assertIn("agents", str(raised.exception))


class ChatModelTest(TestCase):
    """What `chat_model_for` reads before it builds a client."""

    @classmethod
    def setUpTestData(cls):
        """Create the providers and models."""
        fixtures.create_aimodel()

    def test_an_addressed_provider_needs_a_url(self):
        """Ollama is an address, not a service. Without one a client falls back elsewhere."""
        model = AIModel.objects.filter(provider__provider_type=AIProviderTypeChoices.OLLAMA).first()
        integration = model.provider.external_integration
        integration.remote_url = ""
        integration.save()

        with self.assertRaises(agents.AgentBuildError) as raised:
            agents.chat_model_for(model)
        self.assertIn("remote URL", str(raised.exception))

    def test_every_recorded_dialect_has_a_client(self):
        """A provider type with no builder is an agent that cannot be addressed at all."""
        for value, _ in AIProviderTypeChoices.CHOICES:
            self.assertIn(value, agents._CHAT_MODEL_BUILDERS)  # pylint: disable=protected-access


CHAT_MODEL_CLASSES = {
    AIProviderTypeChoices.OPENAI: "langchain_openai.ChatOpenAI",
    AIProviderTypeChoices.OPENAI_COMPATIBLE: "langchain_openai.ChatOpenAI",
    AIProviderTypeChoices.ANTHROPIC: "langchain_anthropic.ChatAnthropic",
    AIProviderTypeChoices.OLLAMA: "langchain_ollama.ChatOllama",
}
"""The class that each builder imports, as a patch target."""

OPENAI_TYPES = (AIProviderTypeChoices.OPENAI, AIProviderTypeChoices.OPENAI_COMPATIBLE)


def header_types():
    """Return the provider types that take Headers here. Anthropic needs langchain-anthropic 1.7.13 or later."""
    from langchain_anthropic import ChatAnthropic  # pylint: disable=import-outside-toplevel

    refused = () if "http_client" in ChatAnthropic.model_fields else (AIProviderTypeChoices.ANTHROPIC,)
    return [value for value, _ in AIProviderTypeChoices.CHOICES if value not in refused]


def http_clients(chat_model, provider_type):
    """Return the sync and the async HTTP client under a chat model."""
    # pylint: disable=protected-access
    if provider_type in OPENAI_TYPES:
        return chat_model.root_client._client, chat_model.root_async_client._client
    return chat_model._client._client, chat_model._async_client._client


def sdk_headers(chat_model, provider_type):
    """Return the headers that the sync and the async SDK client put on each request."""
    # pylint: disable=protected-access
    if provider_type in OPENAI_TYPES:
        return chat_model.root_client.default_headers, chat_model.root_async_client.default_headers
    if provider_type == AIProviderTypeChoices.ANTHROPIC:
        return chat_model._client.default_headers, chat_model._async_client.default_headers
    return chat_model._client._client.headers, chat_model._async_client._client.headers


@skipUnless(LANGCHAIN_INSTALLED, "The agents extra is not installed.")
class ChatModelHeadersTest(TestCase):
    """Test that a chat model sends the Headers of its provider's integration, and only to that host."""

    HEADERS = {"x-opencode-session": "s-1"}

    @classmethod
    def setUpTestData(cls):
        """Create the providers and models."""
        fixtures.create_aimodel()

    def build(self, provider_type, headers, verify_ssl=True):
        """Build the chat model of "Test One" as `provider_type`, with these Headers on its integration."""
        AIProvider.objects.filter(name="Test One").update(provider_type=provider_type)
        integration = ExternalIntegration.objects.get(name="Test Integration One")
        integration.headers = headers
        integration.verify_ssl = verify_ssl
        integration.save()
        return agents.chat_model_for(AIModel.objects.get(name="Test One"))

    def build_kwargs(self, provider_type, headers, verify_ssl=True):
        """Return the keyword arguments that the builder gives the chat model class."""
        with mock.patch(CHAT_MODEL_CLASSES[provider_type]) as chat_class:
            self.build(provider_type, headers, verify_ssl)
        return chat_class.call_args.kwargs

    def assert_refused_without(self, headers, marker):
        """Assert that the build refuses these Headers and that the message does not hold `marker`."""
        with self.assertRaises(agents.AgentBuildError) as raised:
            self.build(AIProviderTypeChoices.OPENAI, headers)
        self.assertNotIn(marker, str(raised.exception))

    def headers_after_redirect(self, client_class, http, target):
        """Return the headers of the request that `client_class` sends after a redirect to `target`."""
        followed = []

        def handler(request):
            if request.url.path == "/x":
                return http.Response(302, headers={"Location": target})
            followed.append(request.headers)
            return http.Response(200)

        transport = http.MockTransport(handler)
        with client_class(transport=transport, headers=self.HEADERS, follow_redirects=True) as client:
            client.get("https://a.example/x")
        return followed[0]

    def assert_redirects_keep_headers_on_origin(self, client_class, http):
        """Assert that the headers follow a same-origin redirect only."""
        self.assertNotIn("x-opencode-session", self.headers_after_redirect(client_class, http, "https://b.example/y"))
        self.assertIn("x-opencode-session", self.headers_after_redirect(client_class, http, "https://a.example/z"))

    def assert_redirect_safe(self, provider_type, http):
        """Assert that both clients follow redirects with a class that keeps the headers on their origin."""
        sync_client, async_client = http_clients(self.build(provider_type, self.HEADERS), provider_type)
        self.assertTrue(sync_client.follow_redirects and async_client.follow_redirects)
        self.assertIn("_redirect_headers", vars(type(async_client)))
        self.assert_redirects_keep_headers_on_origin(type(sync_client), http)

    def test_each_provider_type_sends_the_integration_headers(self):
        """OpenCode Go refuses a call without its session header, whatever the client."""
        for provider_type in header_types():
            with self.subTest(provider_type=provider_type):
                chat_model = self.build(provider_type, self.HEADERS)
                for headers in sdk_headers(chat_model, provider_type):
                    self.assertEqual(headers["x-opencode-session"], "s-1")

    def test_each_provider_type_builds_as_before_without_headers(self):
        """An integration with no Headers gives each client the keyword arguments it got before."""
        for provider_type, _ in AIProviderTypeChoices.CHOICES:
            with self.subTest(provider_type=provider_type):
                kwargs = self.build_kwargs(provider_type, {})
                self.assertNotIn("default_headers", kwargs)
                self.assertNotIn("client_kwargs", kwargs)

    def test_ollama_keeps_verify_beside_the_headers(self):
        """The Headers join the TLS setting in `client_kwargs`. They do not replace it."""
        kwargs = self.build_kwargs(AIProviderTypeChoices.OLLAMA, self.HEADERS, verify_ssl=False)
        self.assertEqual(kwargs["client_kwargs"], {"verify": False, "headers": self.HEADERS, "follow_redirects": False})

    def test_a_header_template_renders_against_the_provider(self):
        """A header value renders with `obj` set to the AI Provider, the same as discovery."""
        chat_model = self.build(AIProviderTypeChoices.OPENAI, {"x-opencode-session": "nautobot-{{ obj.name }}"})
        self.assertEqual(chat_model.root_client.default_headers["x-opencode-session"], "nautobot-Test One")

    def test_a_header_that_does_not_render_hides_its_value(self):
        """A template error can quote the template, and a header template can hold a credential."""
        self.assert_refused_without({"x-opencode-session": "MARKER-5 {{ obj.name"}, "MARKER-5")

    def test_headers_that_are_not_an_object_are_refused(self):
        """A client takes a mapping of names to values, and a list is not one."""
        self.assert_refused_without(["x-opencode-session", "MARKER-6"], "MARKER-6")

    def test_header_values_become_strings(self):
        """A JSON number or boolean goes on the wire in its JSON spelling."""
        kwargs = self.build_kwargs(AIProviderTypeChoices.OPENAI, {"x-retry": 3, "x-flag": True})
        self.assertEqual(kwargs["default_headers"], {"x-retry": "3", "x-flag": "true"})

    def test_a_header_that_a_client_cannot_send_is_refused(self):
        """A value that an HTTP client refuses at request time makes an error that can quote it."""
        for value in (None, "MARKER-8\r\nx-b: 1", "MARKER-8 é", "MARKER-8\x01", "MARKER-8\x7f", " MARKER-8"):
            with self.subTest(value=value):
                self.assert_refused_without({"x-a": value}, "MARKER-8")
        with self.subTest(name="x MARKER-8"):
            self.assert_refused_without({"x MARKER-8": "1"}, "MARKER-8")

    def test_the_build_logs_no_header_value(self):
        """A log line goes to more readers than the integration does."""
        for provider_type in header_types():
            with self.subTest(provider_type=provider_type):
                with self.assertNoLogs("nautobot_ai_models", level="DEBUG"):
                    self.build(provider_type, {"x-opencode-session": "MARKER-9"})

        if AIProviderTypeChoices.ANTHROPIC not in header_types():
            return
        with self.assertLogs("nautobot_ai_models", level="DEBUG") as logs:
            self.build(AIProviderTypeChoices.ANTHROPIC, {"x-opencode-session": "MARKER-9"}, verify_ssl=False)
        self.assertFalse([line for line in logs.output if "MARKER-9" in line])

    def test_a_model_gets_the_headers_of_its_own_provider(self):
        """A fallback model on another provider does not get the Headers of the primary provider."""
        self.build(AIProviderTypeChoices.OPENAI, self.HEADERS)
        chat_model = agents.chat_model_for(AIModel.objects.get(name="Test Two"))
        self.assertNotIn("x-opencode-session", sdk_headers(chat_model, AIProviderTypeChoices.ANTHROPIC)[0])

    def test_openai_types_drop_the_headers_on_a_cross_origin_redirect(self):
        """httpx removes only `Authorization` on a cross-origin redirect, so a custom header needs this."""
        import httpx  # pylint: disable=import-outside-toplevel

        for provider_type in OPENAI_TYPES:
            with self.subTest(provider_type=provider_type):
                self.assert_redirect_safe(provider_type, httpx)

    def test_anthropic_drops_the_headers_on_a_cross_origin_redirect(self):
        """The Anthropic client runs on httpx2, which has the same redirect rule as httpx."""
        if AIProviderTypeChoices.ANTHROPIC not in header_types():
            self.skipTest("The installed langchain-anthropic takes no HTTP client.")
        import httpx2  # pylint: disable=import-outside-toplevel

        self.assert_redirect_safe(AIProviderTypeChoices.ANTHROPIC, httpx2)

    def test_anthropic_refuses_headers_without_an_http_client_field(self):
        """Before langchain-anthropic 1.7.13, a redirect-safe client cannot reach the Anthropic SDK."""
        with mock.patch("langchain_anthropic.ChatAnthropic", model_fields={}) as chat_class:
            with self.assertRaises(agents.AgentBuildError) as raised:
                self.build(AIProviderTypeChoices.ANTHROPIC, {"x-opencode-session": "MARKER-16"})
        chat_class.assert_not_called()
        self.assertNotIn("MARKER-16", str(raised.exception))
        self.assertIn("1.7.13", str(raised.exception))

    def test_ollama_does_not_follow_a_redirect_with_headers(self):
        """The Ollama client builds its own HTTP client, so it cannot take a redirect-safe class."""
        provider_type = AIProviderTypeChoices.OLLAMA
        for client in http_clients(self.build(provider_type, self.HEADERS), provider_type):
            self.assertFalse(client.follow_redirects)

    def test_without_headers_the_clients_are_as_before(self):
        """Redirect protection applies only when the integration has Headers."""
        self.assertNotIn("http_client", self.build_kwargs(AIProviderTypeChoices.OPENAI, {}))
        self.assertNotIn("http_client", self.build_kwargs(AIProviderTypeChoices.ANTHROPIC, {}))
        kwargs = self.build_kwargs(AIProviderTypeChoices.OLLAMA, {}, verify_ssl=False)
        self.assertEqual(kwargs["client_kwargs"], {"verify": False})

    def test_a_client_without_the_redirect_hook_does_not_follow_redirects(self):
        """No hook means no way to remove the headers, so the client must not follow a redirect."""
        with mock.patch("nautobot_ai_models.services.agents.redirect_safe_client_class", return_value=None):
            with self.assertLogs("nautobot_ai_models", level="WARNING") as logs:
                chat_model = self.build(AIProviderTypeChoices.OPENAI, self.HEADERS)
        for client in http_clients(chat_model, AIProviderTypeChoices.OPENAI):
            self.assertFalse(client.follow_redirects)
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("s-1", logs.output[0])


class JobRefusalTest(TestCase):
    """Test the gate on a Job tool.

    `JobResult.enqueue_job` checks nothing: no `extras.run_job` permission, no `Job.enabled` flag,
    and no approval workflow. All three live in Nautobot's own run view, and this path does not go
    through that view, so the tool checks them itself.
    """

    @classmethod
    def setUpTestData(cls):
        """Find a Job to bind, and two users to try it as."""
        cls.job = Job.objects.filter(installed=True).first()
        cls.permitted = mock.Mock(spec=["has_perm"])
        cls.permitted.has_perm.return_value = True
        cls.refused = mock.Mock(spec=["has_perm"])
        cls.refused.has_perm.return_value = False

    def test_a_permitted_user_and_a_runnable_job_are_not_refused(self):
        """The ordinary case has to survive every check."""
        self.job.enabled = True

        self.assertIsNone(agents._job_refusal(self.job, self.permitted))  # pylint: disable=protected-access

    def test_a_disabled_job_is_refused(self):
        """Disabled is how an administrator takes a Job out of service, and how every Job arrives."""
        self.job.enabled = False

        refusal = agents._job_refusal(self.job, self.permitted)  # pylint: disable=protected-access

        self.assertIsNotNone(refusal)
        self.assertIn("disabled", refusal)

    def test_a_user_without_the_run_permission_is_refused(self):
        """Otherwise binding a tool would be a way around `extras.run_job`."""
        self.job.enabled = True

        refusal = agents._job_refusal(self.job, self.refused)  # pylint: disable=protected-access

        self.assertIsNotNone(refusal)
        self.assertIn("permission", refusal)
        self.refused.has_perm.assert_called_once_with("extras.run_job", self.job)

    def test_a_job_taking_sensitive_variables_is_refused(self):
        """A model would have to be handed the secret to fill them in."""
        self.job.enabled = True
        self.job.has_sensitive_variables = True

        refusal = agents._job_refusal(self.job, self.permitted)  # pylint: disable=protected-access

        self.assertIsNotNone(refusal)
        self.assertIn("sensitive", refusal)

    def test_a_job_needing_approval_is_submitted_rather_than_started(self):
        """An approval workflow that an agent could walk past is not an approval workflow."""
        scheduled = mock.Mock()
        scheduled.has_approval_workflow_definition.return_value = True
        scheduled.pk = uuid.uuid4()

        with mock.patch("nautobot.extras.models.ScheduledJob.create_schedule", return_value=scheduled):
            answer = agents._start_or_submit(self.job, self.permitted, {})  # pylint: disable=protected-access

        self.assertIn("approve", answer)
        scheduled.delete.assert_not_called()

    def test_a_job_needing_no_approval_is_started(self):
        """The schedule exists only to ask the question, so it goes again once it is answered."""
        scheduled = mock.Mock()
        scheduled.has_approval_workflow_definition.return_value = False
        job_result = mock.Mock(pk=uuid.uuid4())

        with mock.patch("nautobot.extras.models.ScheduledJob.create_schedule", return_value=scheduled):
            with mock.patch("nautobot.extras.models.JobResult.enqueue_job", return_value=job_result) as enqueued:
                answer = agents._start_or_submit(self.job, self.permitted, {})  # pylint: disable=protected-access

        self.assertIn("Started", answer)
        scheduled.delete.assert_called_once()
        enqueued.assert_called_once_with(self.job, self.permitted, job_kwargs={})


class UniqueToolNameTest(TestCase):
    """Rule G5, across every source of a tool rather than within the tool bindings."""

    @classmethod
    def setUpTestData(cls):
        """Create an agent with tools bound."""
        fixtures.create_aiagenttool()

    def test_two_tools_of_one_name_are_refused(self):
        """A model offered both has no way to say which it meant."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        clash = [mock.Mock(name="first"), mock.Mock(name="second")]
        for each in clash:
            each.name = "lookup_device"

        with self.assertRaises(agents.AgentBuildError) as raised:
            agents._check_names_are_unique(agent, clash)  # pylint: disable=protected-access

        self.assertIn("lookup_device", str(raised.exception))

    def test_a_list_with_no_repeat_passes(self):
        """The check must not refuse an ordinary build."""
        agent = AIAgent.objects.get(name="Test Supervisor")
        fine = [mock.Mock(), mock.Mock()]
        fine[0].name, fine[1].name = "one", "two"

        agents._check_names_are_unique(agent, fine)  # pylint: disable=protected-access

    def test_a_second_specialist_of_one_name_is_separated(self):
        """`(parent, subagent)` is unique and `tool_name` is not, so two can carry one name."""
        taken = {"expert"}

        self.assertEqual(agents.wire_unique("expert", "specialist", taken), "expert_2")


def whoami(hostname: str, *, user) -> str:
    """Say who asked about a host."""
    return f"{hostname} for {user}"


def count_type(count: int, *, user) -> str:
    """Name the type of the count that arrives."""
    return f"{type(count).__name__} {count} for {user}"


def scaled_amount(amount: "Decimal", *, user) -> str:
    """Name the type of the amount that arrives."""
    return f"{type(amount).__name__} {amount} for {user}"


class TakesUserTestCase(EmptyRegistryMixin, TestCase):
    """An agent bound to one registered tool that takes the build user."""

    tool_function = staticmethod(whoami)

    def setUp(self):
        """Register `tool_function` with `takes_user=True` and bind it to a spare agent."""
        super().setUp()
        fixtures.create_aimodel()
        tools.register_ai_tool(self.tool_function, writable=False, takes_user=True)
        registered = tools.get_registered_tool(self.tool_function.__name__)
        ai_tool = AITool.objects.create(
            name=registered.name,
            description=registered.description,
            argument_schema=registered.argument_schema,
            kind=AIToolKindChoices.REGISTERED,
            module=registered.module,
            writable=False,
            advertised_read_only=True,
            definition_fingerprint=registered.definition_fingerprint,
        )
        self.agent = spare_agent("Test User Agent")
        AIAgentTool.objects.create(agent=self.agent, ai_tool=ai_tool)

    def resolve(self, **kwargs):
        """Return the one tool that `resolve_tools` builds, with no LangChain wrapper."""
        with mock.patch.object(agents, "require_langchain", return_value=(None, passthrough_tool)):
            return agents.resolve_tools(self.agent, **kwargs)[0]


class TakesUserTest(TakesUserTestCase):  # pylint: disable=too-many-ancestors
    """Test `_registered_tool` with a tool that takes the build user (AC-8, AC-9)."""

    def test_registered_tool_gets_the_build_user(self):
        """The tool filters by the user that the consuming app built the agent for."""
        call = self.resolve(user=self.user)

        self.assertEqual(call(hostname="dfw-core-01"), f"dfw-core-01 for {self.user}")

    def test_model_supplied_user_is_dropped(self):
        """A model that sends `user` cannot act as somebody else."""
        call = self.resolve(user=self.user)

        self.assertEqual(call(hostname="dfw-core-01", user="admin"), f"dfw-core-01 for {self.user}")

    def test_unknown_argument_is_dropped(self):
        """A key that is not in the schema does not reach the callable."""
        call = self.resolve(user=self.user)

        self.assertEqual(call(hostname="dfw-core-01", verbose=True), f"dfw-core-01 for {self.user}")

    def test_resolve_tools_without_user_refuses_a_tool_that_takes_user(self):
        """A tool that filters by the user has nobody to filter by."""
        with self.assertRaises(agents.AgentBuildError) as raised:
            self.resolve()

        self.assertIn("user=", str(raised.exception))


@skipUnless(LANGCHAIN_INSTALLED, "The agents extra is not installed.")
class TakesUserLangChainTest(TakesUserTestCase):  # pylint: disable=too-many-ancestors
    """Test the LangChain tool that `_registered_tool` builds for a tool that takes the user."""

    def test_langchain_tool_arguments_do_not_include_user(self):
        """The model reads the tool arguments, so `user` must not be one of them."""
        built = agents.resolve_tools(self.agent, user=self.user)[0]

        self.assertEqual(set(built.args), {"hostname"})
        self.assertEqual(built.invoke({"hostname": "dfw-core-01"}), f"dfw-core-01 for {self.user}")

    def test_missing_argument_gives_the_model_an_error_message(self):
        """The model reads the error and can call again. A traceback tells it nothing."""
        from langchain_core.messages import AIMessage  # pylint: disable=import-outside-toplevel
        from langgraph.graph import START, MessagesState, StateGraph  # pylint: disable=import-outside-toplevel
        from langgraph.prebuilt import ToolNode  # pylint: disable=import-outside-toplevel

        built = agents.resolve_tools(self.agent, user=self.user)[0]
        graph = StateGraph(MessagesState)
        graph.add_node("tools", ToolNode([built]))
        graph.add_edge(START, "tools")
        call = {"name": built.name, "args": {"user": "admin"}, "id": "call-1"}

        reply = graph.compile().invoke({"messages": [AIMessage(content="", tool_calls=[call])]})["messages"][-1]

        self.assertEqual(reply.status, "error")
        self.assertIn("hostname", reply.content)


@skipUnless(LANGCHAIN_INSTALLED, "The agents extra is not installed.")
class TakesUserTypedArgumentTest(TakesUserTestCase):  # pylint: disable=too-many-ancestors
    """Test that LangChain validates the arguments of a tool that takes the user."""

    tool_function = staticmethod(count_type)

    def test_langchain_converts_a_string_to_the_annotated_int(self):
        """A model can send "5" for an `int`, and the callable must get the int 5."""
        built = agents.resolve_tools(self.agent, user=self.user)[0]

        self.assertEqual(set(built.args), {"count"})
        self.assertEqual(built.args["count"]["type"], "integer")
        self.assertEqual(built.invoke({"count": "5"}), f"int 5 for {self.user}")

    def test_model_supplied_user_is_dropped_through_langchain(self):
        """A `user` from the model does not reach the callable through the LangChain tool."""
        built = agents.resolve_tools(self.agent, user=self.user)[0]

        self.assertEqual(built.invoke({"count": "5", "user": "admin"}), f"int 5 for {self.user}")


@skipUnless(LANGCHAIN_INSTALLED, "The agents extra is not installed.")
class TakesUserStringAnnotationTest(TakesUserTestCase):  # pylint: disable=too-many-ancestors
    """Test a tool that takes the user and names its types in strings."""

    tool_function = staticmethod(scaled_amount)

    def test_string_annotation_resolves_in_the_module_of_the_tool(self):
        """The service module does not import `Decimal`, so the build must read the tool's module."""
        built = agents.resolve_tools(self.agent, user=self.user)[0]

        self.assertEqual(built.invoke({"amount": "1.5"}), f"Decimal 1.5 for {self.user}")
