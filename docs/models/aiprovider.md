# AI Provider

An AI Provider records one remote LLM endpoint. It does not keep a URL, a header, a TLS setting, or
a credential. A related Nautobot [External Integration](https://docs.nautobot.com/projects/core/en/stable/user-guide/platform-functionality/externalintegration/)
owns all of those. This app does no inference. It only makes a catalog of what is available.

Each AI Provider owns zero or more [AI Models](aimodel.md).

The class is `AIProvider`, not `Provider`. Nautobot core already has `circuits.Provider`. One
unqualified name for two things confuses a reader and an import.

## Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | yes | The unique name of the provider. |
| `description` | string | no | Free text. |
| `external_integration` | foreign key to `extras.ExternalIntegration` | yes | Gives the remote URL, the headers, the TLS settings, the timeout, and the credentials. Protected: Nautobot refuses to delete an External Integration that a provider uses. |
| `provider_type` | choice | yes | The API dialect of this endpoint: `openai`, `anthropic`, `openai_compatible`, or `ollama`. The default is `openai`. A consuming app reads this field to find out how to address the provider. |
| `openai_compatible` | boolean | yes | The endpoint gives the OpenAI API shape, which includes `GET /v1/models`. The default is `True`. The **Discover AI Models** job runs only against a provider that has this flag set. |
| `enabled` | boolean | yes | Whether this provider is in service. The default is `True`. Discovery skips a disabled provider. An app that reads this registry must also skip one. |
| `num_predict` | integer | no | The default maximum number of tokens to generate. `-1` means unlimited. An AI Model can override it. |
| `temperature` | decimal | no | The default sampling temperature, from 0 to 2. An AI Model can override it. |

## Provider type and OpenAI-compatible

The two fields answer different questions. You need both.

- `openai_compatible` answers **can this app discover models here**. The **Discover AI Models** job
  reads it, because `GET /v1/models` is the only discovery endpoint this app knows.
- `provider_type` answers **how does a client address this endpoint**. A consuming app reads it
  before the app sends anything.

Ollama shows the difference. Ollama gives an OpenAI-compatibility layer, so `openai_compatible` is
a true statement about Ollama. But that layer does not return tool calls in the `tool_calls` field.
A model that gets a request for a tool writes the JSON call into the message content, where nothing
can act on it. The native Ollama API returns tool calls correctly. An app that reads only the
boolean addresses Ollama through the compatibility layer and loses tool calling silently. Set
`provider_type` to `ollama` and `openai_compatible` to `True`. This records both facts.

Two of the four types are only an address:

| Type | Needs a remote URL |
|---|---|
| `openai` | no |
| `anthropic` | no |
| `openai_compatible` | yes |
| `ollama` | yes |

A self-hosted vLLM or llama.cpp endpoint has no well-known address.

WARNING: A client with no URL for one of these two types goes to a default endpoint. That endpoint
is another company's API, and the client sends this provider's credential to it. Give an
`openai_compatible` or an `ollama` provider an External Integration with a remote URL. The app
refuses to save one without a URL.

### Providers that existed before this field

The migration that added `provider_type` fills it in from `openai_compatible`. It answers for one
case only.

| Row before the migration | `provider_type` after |
|---|---|
| OpenAI-compatible, with a remote URL | `openai_compatible` |
| OpenAI-compatible, no remote URL | empty |
| Not OpenAI-compatible | empty |

The boolean records only that an endpoint is OpenAI-shaped. It says nothing about what a row that
is not OpenAI-shaped speaks instead, so the migration leaves that row empty.

The `openai_compatible` dialect needs a remote URL, so the migration does not give it to a row that
has none. The migration leaves such a row empty too. Otherwise the next save would fail over the
External Integration, a field that the operator did not touch.

The app refuses to save an empty value. Thus an operator must answer the next time the operator
edits the record. The form shows an empty option for such a row, so no save can write a dialect
that nobody chose.

## How to take a provider out of service

Clear the **Enabled** checkbox. Each of these is a provider-level event, and this field records it:
a contract that ends, a machine that goes down for maintenance, a key that changes, or spend that
must stop now.

CAUTION: The **Discover AI Models** job creates a model with **Enabled** set. A provider that you
take out of service one model at a time comes back on the next discovery run. Do not disable each
model. Clear the flag on the provider.

CAUTION: `AIModel.provider` cascades. If you delete a provider, you also delete each model record
on it, together with the cost data. Do not delete a provider that you want to keep. Clear the flag
on it.

To find out if one model is on offer, read [`AIModel.is_available`](aimodel.md#availability). It
asks one question in place of two.

## Credentials

Attach a Secrets Group to the External Integration. Keep the API key as a secret with the access
type `HTTP(S)` and the secret type `token`. The app reads the key at the point of use. It never
keeps the value.

## Headers

Some providers refuse a call that does not have an extra HTTP header. Put that header in the
**Headers** field of the External Integration, as a JSON object.

WARNING: A header value is not secret. The chat model shows it in its text form and in LangSmith
traces. Keep a credential in the Secrets Group.

For example, OpenCode Go refuses each call that has no `x-opencode-session` header. Set up the
provider like this:

| Setting | Value |
|---|---|
| `provider_type` of the AI Provider | `openai_compatible` |
| **Remote URL** of the External Integration | `https://opencode.ai/inference/go/openai/v1` |
| **Headers** of the External Integration | `{"x-opencode-session": "nautobot-{{ obj.name }}"}` |
| Secrets Group of the External Integration | The OpenCode Go API key, as a `token` secret. See [Credentials](#credentials). |

The **Discover AI Models** Job and the chat model that `build_agent()` makes both send these
Headers. Each renders a header value as a Jinja2 template, with `obj` set to the AI Provider. An
MCP Server uses the Headers of its own External Integration.

A header value is a string, a number, or a boolean. A number or a boolean goes out in its JSON
spelling, for example `3` or `true`. The build of a chat model stops with an error for these
Headers:

- A template that does not render, or Headers that do not render to a JSON object.
- A value that is null, an object, or a list.
- A name that is not an HTTP token, for example a name with a space or a colon, or an empty name.
- A value with a control character other than an inner tab, or with a space or a tab at the start or the end.
- A name or a value with a character outside ASCII.

The error names the External Integration. It does not show a header value.

The chat model does not send the Headers to another host after a redirect, the same as discovery
and MCP. The OpenAI and Anthropic clients remove the Headers on a redirect to another origin. The
Ollama client does not follow a redirect when the integration has Headers. The Anthropic client needs
langchain-anthropic 1.7.13 or later (Python 3.11) for this. With an older version, the build stops.

### A hand-written Authorization header

The chat model sends the token of the Secrets Group as its credential. An `Authorization` header in
Headers changes that:

| Provider type | Effect of `Authorization` in Headers |
|---|---|
| `openai`, `openai_compatible`, `anthropic` | It replaces the header that the client makes from the token. |
| `ollama` | It is the only credential. The Ollama chat model does not send the token. |

The client sets some header names itself, for example `Content-Type`, `User-Agent`, `Host`, and
`anthropic-version`. A name in Headers replaces the value of the client. Do not
set these names unless the provider tells you to. On Ollama, `Content-Type`, `Accept`, and
`User-Agent` in Headers have no effect, because the Ollama client sets them last.
