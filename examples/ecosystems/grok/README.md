# xAI Grok, Grok Bot, Muse, OpenClaw

**Grok Bot / Muse:** add a custom MCP connector with URL https://bridge.example.com/mcp and a
bearer header (or OAuth when the client offers it).

**xAI API (remote MCP tool):**

    from xai_sdk import Client
    from xai_sdk.chat import user
    from xai_sdk.tools import mcp

    chat = Client().chat.create(model="grok-4", tools=[mcp(
        server_url="https://bridge.example.com/mcp",
        extra_headers={"Authorization": "Bearer " + TOKEN})])
    chat.append(user("Do I have new messages?"))
    print(chat.sample().content)

**OpenClaw and other MCP hosts:** any client that speaks MCP Streamable HTTP with a bearer
header works the same way.
