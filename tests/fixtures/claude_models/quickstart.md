# Summarize a support ticket with Claude

A hand-written page for FR-13. The first snippet names a retired model id, the second a
current one, and the third passes a retired id to another library, which is not the
Anthropic SDK and is not checked.

```python
import anthropic

client = anthropic.Anthropic()

# Older pages used claude-2.1 here.
message = client.messages.create(
    model="claude-3-opus-20240229",
    max_tokens=1024,
    messages=[{"role": "user", "content": "Summarize this ticket."}],
)
print(message.content[0].text)
```

The same request with the current model:

```python
from anthropic import Anthropic

MODEL = "claude-opus-5-5"
client = Anthropic()
message = client.messages.create(
    model=MODEL,
    max_tokens=1024,
    messages=[{"role": "user", "content": "Summarize this ticket."}],
)
```

Through a router library instead of the SDK:

```python
import litellm

response = litellm.completion(
    model="claude-3-5-sonnet-20240620",
    messages=[{"role": "user", "content": "Summarize this ticket."}],
)
```
