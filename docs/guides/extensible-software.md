# Designing Extensible Software: A Practical Guide for Applications and AI Agents

Oct 16, 2026 · @Om

> **Threadhaven overrides (take precedence over the text below):**
>
> - The snippets are sketches. Interfaces come from your task card and `AGENTS.md`: the model
>   interface is the async streaming `ModelAdapter.stream()` (P0-09), not a sync `complete()`, and
>   all I/O is async.
> - Secrets come from the vault at call time, never from `.env`; section 4.6's `env_file=".env"`
>   does not apply.
> - Libraries named here (LiteLLM, tenacity, zod, blinker, mitt, XState, OpenFeature,
>   pytest-recording, ESLint plugins) are not approved dependencies. A card must name one, and an
>   agent or LLM framework also needs an ADR. The repo lints TypeScript with Biome.
> - Size limits are the ones in `AGENTS.md`: files <= 300 lines, functions <= 50 lines.
> - Read only the sections your card cites. Add a pattern only once its trigger in section 6 has
>   appeared.

## Introduction

Software stays easy to extend when each change stays local. Changing a pricing rule should mostly touch pricing code, adding a storage provider should mostly touch storage code, and switching an AI model should mostly touch one adapter. You get there by putting the volatile parts of a system behind stable boundaries, and by keeping the code understandable and well tested so you can change it with confidence.

This guide uses an AI agent as its running example because agents concentrate volatility. The model provider, prompts, tools, memory, and UI each change at their own speed, and changing one should never force edits to the others. The principles apply equally to ordinary applications, so short general examples (pricing, orders, shipping) appear wherever they show something the agent example does not.

**How each entry is organized.** Every entry gives a plain-language definition, why it helps, before-and-after code, and when *not* to use it. Agent examples come in Python (the agent backend) and TypeScript + React (the agent UI). Imports and supporting application code are omitted; the snippets are sketches, not a framework.

**How to read the order.** Within each part, entries run from most foundational to most specialized. Parts 1 and 2 shape the code, Part 3 adds extension points, and Part 4 makes change safe. You do not need every approach in one system: start with the day-one set and add each practice when its trigger appears (§6). Adopting everything up front is exactly the over-engineering that §1.1 and §1.2 warn against.

## Priority order at a glance

These ten habits prevent most rewrites, ordered by impact. Simplicity comes first because it is the governing constraint: every other habit is a tool for keeping code changeable, and each should be applied only when its trigger is present.

| # | Habit | Why it ranks here | Sections |
| --- | --- | --- | --- |
| 1 | Keep it simple and build only what today needs | Complexity taxes every future change, and speculative abstractions age worst in fast-moving fields like agent tooling | §1.1, §1.2 |
| 2 | Separate concerns and organize modules by capability | Parts change at different speeds; separated, each change touches one small place | §1.3, §2.1 |
| 3 | Make change safe with tests and, for agents, evals | Tests guard your code; evals guard the agent's behavior. Nobody refactors without them | §4.1 |
| 4 | Depend on interfaces you own at volatile boundaries | Switching a model, database, or API becomes a new adapter, not a rewrite | §1.4, §2.3, §3.1, §3.2 |
| 5 | Define clear contracts and validate every boundary | Swappable parts must keep the same promises, and model output is untrusted input | §1.5, §4.2 |
| 6 | Add extension points where variation is demonstrated | A new tool or provider should be a new file, not an edit to the loop | §1.6, §2.4, §3.3, §3.4 |
| 7 | Version anything other parts depend on | Old and new versions coexist while you migrate, and rollback is one value | §4.3 |
| 8 | Trace every model and tool call | You cannot safely change behavior you cannot see | §4.4 |
| 9 | Compose behaviors instead of inheriting them | Retries, logging, and guardrails become wrappers that work with every implementation | §1.7, §3.5 |
| 10 | Refactor a little, all the time | Patterns are cheapest when the code first asks for them, usually at the third case | §4.5 |

**How the order shifts for AI agents.** In a general application, an interface around infrastructure (habit 4) can wait until a second implementation or a test needs one. In an agent, move it up to second place: model providers are among the most volatile dependencies you will have, the boundary is expensive to retrofit, and the test fake is a second implementation from day one. Tracing (habit 8) also rises, because an agent's behavior emerges from model calls you cannot read in the source code.

## 1. Core design principles

### 1.1 KISS: Keep It Simple

Choose the simplest design that solves today's problem clearly. Simple code is easy to read, easy to test, and, above all, easy to change.

**Why it helps:** You must understand code before you can change it safely, so every extra abstraction is one more thing to learn, navigate, and maintain on every future change. A simple implementation also carries fewer assumptions to undo when requirements shift. In agents, a plain loop and a few clear functions evolve better than layers of chains, graphs, and callbacks; the field moves fast, and simple code is cheap to reshape when best practices change.

**Python (general application)**

```python
# BEFORE: a rule engine for one simple decision
def shipping_fee(total_cents):
    rules = [
        (lambda t: t >= 5000, lambda t: 0),
        (lambda t: True, lambda t: 500),
    ]
    return next(f(total_cents) for test, f in rules if test(total_cents))


# AFTER
def shipping_fee(total_cents):
    return 0 if total_cents >= 5000 else 500
```

**Python (agent backend)**

```python
# BEFORE: a "flexible" pipeline framework for a two-step task
class Step(ABC):
    @abstractmethod
    def run(self, ctx: dict) -> dict: ...

class Pipeline:
    def __init__(self, steps: list[Step], hooks: dict | None = None):
        self.steps, self.hooks = steps, hooks or {}

    def run(self, ctx: dict) -> dict:
        for step in self.steps:
            self._fire("before", step, ctx)
            ctx = step.run(ctx)
            self._fire("after", step, ctx)
        return ctx

class RetrieveStep(Step): ...
class AnswerStep(Step): ...

answer = Pipeline([RetrieveStep(), AnswerStep()]).run({"q": question})["answer"]


# AFTER: one plain function that says what it does
# (LLM and Search are small interfaces; see §1.4)
def answer_question(question: str, llm: LLM, search: Search) -> str:
    docs = search.top_k(question, k=5)
    prompt = render_answer_prompt(question, docs)
    return llm.complete([Message.user(prompt)]).text
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: a pluggable renderer system when there is exactly one message type
const renderers: Record<string, (payload: any) => ReactNode> = {};
export function registerRenderer(kind: string, fn: (payload: any) => ReactNode) {
  renderers[kind] = fn;
}
registerRenderer("text", (p) => <p>{p.value}</p>);

function MessageView({ message }: { message: { kind: string; payload: any } }) {
  const render = renderers[message.kind] ?? renderers.text;
  return <>{render(message.payload)}</>;
}

// AFTER: today there is only text, so just render it
function MessageView({ message }: { message: { text: string } }) {
  return <p>{message.text}</p>;
}
// Once five tool-result types exist, a registry becomes the simple option (§1.6)
```

**When NOT to use it, or when to stop simplifying:** Simple means easy to understand, not fewest lines; a clever one-liner can be less simple than three clear lines. Stop simplifying when it would hide a meaningful distinction, duplicate an important rule, or miss a real performance or reliability requirement. KISS is also no excuse to refuse structure you genuinely need: with five providers or twenty tools, an interface and a registry are the simple design, and a giant if/elif chain is the complex one.

### 1.2 YAGNI: You Aren't Gonna Need It

Don't build features, options, or abstractions until a real requirement needs them. Instead, keep the code understandable enough to extend when that requirement arrives ([Martin Fowler on YAGNI](https://martinfowler.com/bliki/Yagni.html)).

**Why it helps:** Every speculative feature is code, tests, dependencies, and compatibility obligations you must carry and work around. It usually guesses the future wrong, so it gets in the way when the real requirement arrives; waiting gives you better evidence about what an extension point should support. Agents attract speculation (multi-agent orchestration, model routing, long-term memory, plugin marketplaces), so build each one when a use case exists. YAGNI also *supports* investing in tests and refactoring, because those are what keep future changes affordable.

**Python (general application)**

```python
# The only requirement is JSON export.

# BEFORE: implementing hypothetical future formats
def export(data, format="json"):
    if format == "json":
        return json.dumps(data)
    if format == "xml":
        return to_xml(data)
    if format == "yaml":
        return to_yaml(data)
    raise ValueError(format)


# AFTER
def export_json(data):
    return json.dumps(data)
```

**Python (agent backend)**

```python
# BEFORE: built "for the future"; none of these options are used yet
class Agent:
    def __init__(self, llm, tools, *, sub_agents=None, planner="react",
                 memory_backend="redis", voting_strategy=None,
                 enable_reflection=False, max_parallel_tools=8, locale="en"):
        ...


# AFTER: only what today's features need; add a parameter when a feature does
class Agent:
    def __init__(self, llm: LLM, tools: ToolRegistry):
        ...
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: props for features nobody has asked for
type ChatWindowProps = {
  agentId: string;
  multiAgentMode?: boolean;
  theme?: "light" | "dark" | "solarized" | "custom";
  voiceInput?: boolean;
  pluginSlots?: Record<string, ReactNode>;
  layout?: "sidebar" | "fullscreen" | "floating" | "split";
};

// AFTER: the props the product uses today
type ChatWindowProps = {
  agentId: string;
};
```

**When NOT to use it:** YAGNI covers features and abstractions, not quality; it never justifies skipping validation, security, or maintainability work. Invest early in what is expensive to retrofit or hard to reverse: tests, a boundary around the model provider, typed message formats, a version field on anything you store, and a run ID on every run. Also plan for known, committed requirements: if multi-tenancy ships next month, designing for it now isn't speculation.

### 1.3 Separation of concerns and Single Responsibility (the S in SOLID)

Give each piece of code one job and one reason to change. Separation of concerns applies this to the whole system (model calls, tools, memory, persistence, and UI live apart); the Single Responsibility Principle applies it to each module, class, and function ([Robert Martin on SRP](https://blog.cleancoder.com/uncle-bob/2014/05/08/SingleReponsibilityPrinciple.html)). Group code that changes for the same reason. A module can contain several functions or classes and still have one coherent responsibility.

**Why it helps:** Parts of a system change at different speeds. In an agent you tweak prompts weekly, add tools monthly, and switch models a few times a year. Tangled together, every change is a risky edit to the same file; separated, each change touches one small place and can be tested on its own, while thin orchestration code coordinates the pieces.

**Python (general application)**

```python
# BEFORE: pricing, database access, and HTML are intertwined
def checkout(items):
    total = sum(item.price_cents for item in items)
    db.save_invoice(total)
    return f"<p>Total: {total}</p>"


# AFTER: pricing.py
def total_cents(items):
    return sum(item.price_cents for item in items)

# checkout.py: coordinates separate responsibilities
def checkout(items, invoices, render):
    total = total_cents(items)
    invoices.save(total)
    return render(total)
```

**Python (agent backend)**

```python
# BEFORE: one class builds prompts, calls the API, parses tools, and stores history
class Agent:
    def __init__(self):
        self.client = OpenAI()
        self.history = []

    def run(self, user_msg: str) -> str:
        self.history.append({"role": "user", "content": user_msg})
        system = "You are a helpful assistant. Today is " + str(date.today())
        resp = self.client.chat.completions.create(
            model="gpt-4o",
            messages=[{"role": "system", "content": system}, *self.history],
        )
        text = resp.choices[0].message.content
        if text.startswith("SEARCH:"):  # tool parsing mixed into the loop
            text = requests.get("https://search.example.com", params={"q": text[7:]}).text
        self.history.append({"role": "assistant", "content": text})
        return text


# AFTER: each concern has one home; the agent only coordinates
class Agent:
    def __init__(self, llm: LLM, tools: ToolRegistry, memory: Memory, prompts: PromptLibrary):
        self.llm, self.tools, self.memory, self.prompts = llm, tools, memory, prompts

    def run(self, user_msg: str, max_steps: int = 10) -> str:
        self.memory.add(Message.user(user_msg))
        for _ in range(max_steps):
            messages = [self.prompts.system(), *self.memory.recent()]
            reply = self.llm.complete(messages, self.tools.specs())
            self.memory.add(Message.assistant(reply))
            if not reply.tool_calls:
                return reply.text
            for call in reply.tool_calls:
                result = self.tools.execute(call.name, call.args)
                self.memory.add(Message.tool_result(call.id, result))
        raise StepLimitExceeded(max_steps)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: one component fetches, parses provider output, owns state, and renders
function ChatPage() {
  const [messages, setMessages] = useState<any[]>([]);
  const [input, setInput] = useState("");

  async function send() {
    const res = await fetch("/api/agent", { method: "POST", body: JSON.stringify({ input }) });
    const data = await res.json();
    const text = data.choices?.[0]?.message?.content ?? data.output; // provider details leak into the UI
    setMessages((m) => [...m, { role: "user", content: input }, { role: "assistant", content: text }]);
    setInput("");
  }

  return (
    <div>
      {messages.map((m, i) => <p key={i} className={m.role}>{m.content}</p>)}
      <input value={input} onChange={(e) => setInput(e.target.value)} />
      <button onClick={send}>Send</button>
    </div>
  );
}

// AFTER: data access, state, and presentation live apart

// api/agentClient.ts: talks to the backend and returns your own types
export async function sendMessage(text: string): Promise<ChatMessage> {
  const res = await fetch("/api/agent", { method: "POST", body: JSON.stringify({ text }) });
  return ChatMessage.parse(await res.json()); // zod schema from §1.8
}

// hooks/useChat.ts: owns conversation state
export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const send = async (text: string) => {
    setMessages((m) => [...m, { role: "user", content: text }]);
    const reply = await sendMessage(text);
    setMessages((m) => [...m, reply]);
  };
  return { messages, send };
}

// components/ChatPage.tsx: only renders
export function ChatPage() {
  const { messages, send } = useChat();
  return (
    <>
      <MessageList messages={messages} />
      <Composer onSend={send} />
    </>
  );
}
```

**When NOT to use it:** Don't split a 50-line prototype into five files on day one; separation pays off once parts change independently. Don't split so finely that understanding one behavior means opening ten files, and remember that SRP does not require one method per class. A useful test: code that always changes together belongs together.

### 1.4 Dependency Inversion (the D in SOLID)

Core logic should depend on small interfaces it owns ("something that can complete a chat", "something that can save an order"), not on concrete vendors ("the Anthropic SDK", "the SQL store"). Concrete implementations plug in from the outside.

Two related ideas are easy to confuse:

- **Dependency Inversion** is about direction: business logic depends on contracts for the capabilities it needs, and infrastructure implements those contracts.
- **Dependency Injection** is the mechanism: the code that uses a capability receives it from outside, often as an ordinary function argument or constructor parameter (§3.1).

**Why it helps:** Model providers, vector databases, and search APIs will change during your project's life. With dependency inversion, a switch means writing one adapter instead of editing every file that calls the model. It also lets you test business logic without network calls, credentials, or database configuration.

**Python (agent backend)**

```python
# BEFORE: business logic is welded to one vendor's SDK
import anthropic

class Summarizer:
    def __init__(self):
        self.client = anthropic.Anthropic()

    def summarize(self, text: str) -> str:
        msg = self.client.messages.create(
            model="claude-sonnet-5-5",
            max_tokens=500,
            messages=[{"role": "user", "content": f"Summarize: {text}"}],
        )
        return msg.content[0].text


# AFTER: logic depends on an interface you own
from typing import Protocol

class LLM(Protocol):
    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMReply: ...

class Summarizer:
    def __init__(self, llm: LLM):
        self.llm = llm

    def summarize(self, text: str) -> str:
        return self.llm.complete([Message.user(f"Summarize: {text}")]).text

# Vendor code lives in adapters (§3.2). Tests pass a fake:
class FakeLLM:
    def complete(self, messages, tools=None) -> LLMReply:
        return LLMReply(text="A short summary.", tool_calls=[])
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the component is welded to one endpoint and response shape
function AgentPanel() {
  const [answer, setAnswer] = useState("");
  const ask = async (q: string) => {
    const res = await fetch("https://api.myagent.com/v1/run", {
      method: "POST",
      body: JSON.stringify({ q }),
    });
    setAnswer((await res.json()).output);
  };
  return <QuestionForm onAsk={ask} answer={answer} />;
}

// AFTER: the component depends on an interface; the app picks the implementation
export interface AgentClient {
  ask(question: string): Promise<string>;
}

export function AgentPanel({ client }: { client: AgentClient }) {
  const [answer, setAnswer] = useState("");
  const ask = async (q: string) => setAnswer(await client.ask(q));
  return <QuestionForm onAsk={ask} answer={answer} />;
}

// Real app:      <AgentPanel client={new HttpAgentClient(config.apiUrl)} />
// Tests, demos:  <AgentPanel client={{ ask: async () => "Canned answer" }} />
```

**When NOT to use it:** Skip interfaces for stable things you will never swap or fake: the standard library, string and math functions, pure helpers, plain data classes. For external services (models, databases, third-party APIs) the interface pays off immediately, because your test fake is already the second implementation. In a throwaway spike, calling the SDK directly is fine, and you never need a DI framework when explicit parameters keep construction clear.

### 1.5 Clear contracts and Liskov Substitution (the L in SOLID)

An interface is more than its method names. It also promises accepted inputs, outputs, units, errors, side effects, and invariants. Liskov Substitution means any implementation must work wherever the interface is expected, with no surprises, because it honors that whole contract.

**Why it helps:** Interfaces only pay off if you can actually swap implementations. If one model adapter returns tool calls in a different shape, or raises a vendor exception where another returns `None`, every caller starts special-casing providers again. Substitutable implementations keep the core unaware of which one is plugged in.

Document the details that matter: milliseconds versus seconds, whether a function mutates its input, what happens when a record is missing. Types communicate structure; contract tests (§4.1) check the behavioral promises types cannot express.

**Python (general application)**

```python
# Contract: read(key) returns bytes; missing keys raise KeyError.

# BEFORE: this implementation unexpectedly returns None
class MemoryReader:
    def __init__(self, files):
        self.files = files

    def read(self, key):
        return self.files.get(key)


# AFTER
class MemoryReader:
    def __init__(self, files):
        self.files = files

    def read(self, key: str) -> bytes:
        """Return file contents; raise KeyError if absent."""
        return self.files[key]
```

**Python (agent backend)**

```python
# BEFORE: same method name, different contracts, so callers special-case
class OpenAILLM:
    def complete(self, messages) -> dict: ...        # raw vendor dict

class LocalLLM:
    def complete(self, messages) -> str | None: ...  # a string, or None on timeout

reply = llm.complete(messages)
text = reply["choices"][0]["message"]["content"] if isinstance(reply, dict) else (reply or "")


# AFTER: every implementation returns the same types and raises the same errors
@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

@dataclass
class LLMReply:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage = field(default_factory=Usage)  # used by tracing (§4.4) and events (§3.6)

class LLMError(Exception):
    """Every adapter translates vendor errors and timeouts into this."""

class LLMRateLimited(LLMError):
    """A rate limit, so retry wrappers (§3.5) can recognize it without vendor types."""

class OpenAILLM:
    def complete(self, messages, tools=None) -> LLMReply: ...

class LocalLLM:
    def complete(self, messages, tools=None) -> LLMReply: ...  # raises LLMError on timeout

reply = llm.complete(messages)  # callers never check which provider they have
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: two transports share an interface but behave differently, so the hook special-cases them
interface AgentTransport {
  stream(input: string, onEvent: (e: any) => void): void;
}
// SseTransport sends the full text so far; WsTransport sends only the new chunk
function useAgentStream(transport: AgentTransport, kind: "sse" | "ws") {
  const [text, setText] = useState("");
  const run = (input: string) =>
    transport.stream(input, (e) => setText((prev) => (kind === "sse" ? e.text : prev + e.chunk)));
  return { text, run };
}

// AFTER: the contract is precise, and every transport honors it
interface AgentTransport {
  /** Emits only new text, then calls onDone exactly once. Returns a cancel function. */
  stream(
    input: string,
    handlers: { onDelta(text: string): void; onDone(): void; onError(e: Error): void }
  ): () => void;
}

function useAgentStream(transport: AgentTransport) {
  const [text, setText] = useState("");
  const run = (input: string) => {
    setText("");
    return transport.stream(input, {
      onDelta: (t) => setText((prev) => prev + t),
      onDone: () => {},
      onError: (e) => console.error(e),
    });
  };
  return { text, run };
}
```

**When NOT to force it:** Liskov is a rule to respect whenever you write an interface, not a pattern to add. A small internal function may need only a clear name and a docstring. The over-engineering risk is forcing genuinely different things behind one interface: if one model accepts images and another doesn't, don't silently drop images; expose the capability (`supports_images`) or use a separate interface. Likewise, avoid inheritance used merely to reuse code when the subclass cannot honor its parent's contract (§1.7). A shared contract test suite (§4.1) proves every implementation, including your fakes, behaves the same.

### 1.6 Open/Closed (the O in SOLID)

Add new behavior by adding new code, not by editing code that already works. The stable core stays closed to edits and offers well-defined slots where a demonstrated area of variation can be extended. Open/Closed does not forbid changing existing code; it targets the hot spots you would otherwise edit again and again.

**Why it helps:** "Add a tool" is the most common change in an agent's life. If every tool means editing the loop's if/elif chain, each addition risks breaking the others. With an extension point, a new tool is a new file and the loop never changes. Strategy (§3.3), Factory + Registry (§3.4), and plugins (§2.4) are the usual mechanisms.

**Python (agent backend)**

```python
# BEFORE: every new tool means editing this function
def execute_tool(name: str, args: dict) -> str:
    if name == "web_search":
        return web_search(args["query"])
    elif name == "calculator":
        return calculate(args["expression"])
    elif name == "send_email":
        return send_email(args["to"], args["body"])
    raise ValueError(f"Unknown tool {name}")


# AFTER: tools plug into a registry; the executor never changes
class Tool(Protocol):
    name: str
    description: str
    def run(self, **kwargs) -> str: ...

class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()):
        self._tools = {t.name: t for t in tools}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def execute(self, name: str, args: dict) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'"  # the model can recover
        return tool.run(**args)

registry = ToolRegistry([WebSearchTool(), CalculatorTool()])
registry.register(SendEmailTool())  # a new tool adds code; nothing existing is edited
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: every new tool's result view means editing this component
function ToolResult({ result }: { result: ToolResultData }) {
  if (result.tool === "web_search") return <SearchResults items={result.data.items} />;
  if (result.tool === "chart") return <Chart spec={result.data.spec} />;
  if (result.tool === "weather") return <WeatherCard forecast={result.data} />;
  return <pre>{JSON.stringify(result.data)}</pre>;
}

// AFTER: views register by tool name; ToolResult never changes
type ToolView = React.ComponentType<{ data: unknown }>;
const toolViews = new Map<string, ToolView>();

export function registerToolView(tool: string, view: ToolView) {
  toolViews.set(tool, view);
}

export function ToolResult({ result }: { result: ToolResultData }) {
  const View = toolViews.get(result.tool) ?? JsonView;
  return <View data={result.data} />;
}

// features/weather/index.ts: the new tool registers its own view
registerToolView("weather", WeatherCard);
```

**When NOT to use it:** Build extension points only where variation has happened or is certain. One tool for three months? An if-statement is fine; refactor to a registry when the second or third arrives. Don't try to close the whole codebase to edits either: code you own should simply be edited when requirements change, so reserve Open/Closed for hot spots.

### 1.7 Composition over inheritance

Build behavior by combining small parts ("has a") instead of stacking subclasses ("is a").

**Why it helps:** Agents vary along independent axes: model, tool set, memory, planning style, guardrails. Inheritance needs a subclass for every combination, while composition mixes parts at construction time. Deep hierarchies built mainly for reuse also make subclasses inherit assumptions they cannot safely preserve (§1.5); with composition, changing one part never forces you to reshape a class hierarchy.

**Python (agent backend)**

```python
# BEFORE: a subclass for every combination of features
class BaseAgent: ...
class ResearchAgent(BaseAgent): ...
class ResearchAgentWithMemory(ResearchAgent): ...
class ResearchAgentWithMemoryAndGuardrails(ResearchAgentWithMemory): ...
class SupportAgentWithMemory(BaseAgent): ...  # duplicates the memory logic


# AFTER: one Agent class, assembled from parts
research_agent = Agent(
    llm=smart_llm,
    tools=ToolRegistry([WebSearch(), ReadUrl()]),
    memory=SummaryMemory(max_tokens=4000),
    guardrails=[PiiFilter()],
)
support_agent = Agent(
    llm=fast_llm,
    tools=ToolRegistry([LookupOrder(), RefundOrder()]),
    memory=SummaryMemory(max_tokens=2000),
)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: variants built by extending a base component and overriding pieces
class BaseChat extends React.Component<ChatProps> {
  renderHeader() { return <h2>Assistant</h2>; }
  renderToolResult(r: ToolResultData) { return <pre>{JSON.stringify(r)}</pre>; }
  render() { /* layout that calls the render* methods */ }
}
class SupportChat extends BaseChat {
  renderHeader() { return <h2>Support</h2>; }
  renderToolResult(r: ToolResultData) { return <OrderCard result={r} />; }
}

// AFTER: compose small pieces; each variant is just a different arrangement
function SupportChat() {
  const chat = useChat("support-agent");
  return (
    <ChatShell header={<AgentHeader name="Support" />}>
      <MessageList messages={chat.messages} renderToolResult={(r) => <OrderCard result={r} />} />
      <Composer onSend={chat.send} placeholder="Describe your issue" />
    </ChatShell>
  );
}
```

**When NOT to use it:** Inheritance is fine for shallow, genuine "is a" relationships, such as a `BaseTool` that supplies default error formatting one level deep. Framework base classes (Pydantic's `BaseModel`, `Exception`) are fine too. The warning signs are hierarchies three or more levels deep, subclasses that override most of their parent, and subclasses that cannot honor their parent's contract.

### 1.8 DRY: Don't Repeat Yourself (and its trap)

Every piece of knowledge, such as a business rule, a schema, or a prompt fragment, should have one authoritative home ([The Pragmatic Programmer's tips](https://pragprog.com/tips/)). DRY targets the same policy maintained independently in several places, not code that merely looks alike.

**Why it helps:** Duplicated knowledge must be changed in several places, and the copy you miss becomes a bug. Changing a free-delivery threshold should be one edit, not a hunt through the web and mobile clients. The classic agent case is a tool's arguments defined twice, once in the function and once in the JSON schema sent to the model. The two drift apart, and the model calls the tool with arguments your code doesn't accept.

**Python (agent backend)**

```python
# BEFORE: the tool's arguments are written twice, and they have already drifted
def search_web(query: str, max_results: int = 5) -> list[dict]: ...

SEARCH_TOOL = {
    "name": "search_web",
    "input_schema": {
        "type": "object",
        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},  # "limit" != "max_results"
        "required": ["query"],
    },
}


# AFTER: one Pydantic model is the single source of truth
from pydantic import BaseModel, Field

class SearchArgs(BaseModel):
    query: str = Field(description="What to search for")
    max_results: int = Field(5, ge=1, le=20)

def search_web(args: SearchArgs) -> list[dict]: ...

SEARCH_TOOL = {
    "name": "search_web",
    "input_schema": SearchArgs.model_json_schema(),  # generated, so it can't drift
}
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the message shape is retyped in several components, and the copies drift
function MessageBubble({ msg }: { msg: { role: "user" | "assistant"; text: string } }) { /* ... */ }
function ExportButton({ msgs }: { msgs: { role: string; content: string }[] }) { /* ... */ }

// AFTER: one schema; the TypeScript type is inferred from it
import { z } from "zod";

export const ChatMessage = z.object({
  role: z.enum(["user", "assistant", "tool"]),
  content: z.string(),
});
export type ChatMessage = z.infer<typeof ChatMessage>;

function MessageBubble({ msg }: { msg: ChatMessage }) { /* ... */ }
function ExportButton({ msgs }: { msgs: ChatMessage[] }) { /* ... */ }
```

**When NOT to use it:** Similar-looking code can represent different concepts. A five-day cancellation window and a five-day retention window may evolve independently; sharing a constant because both currently equal 5 couples them for no reason. Likewise, two prompts that are 80% similar but do different jobs (a summarizer and a classifier) should usually stay separate, because merging them behind flags couples things that will evolve differently.

Ask one question: *would these pieces necessarily change together?* If not, leave them apart. Follow the rule of three and wait for the third repetition before abstracting; as Sandi Metz argues, duplication costs far less than the wrong abstraction.

### 1.9 Interface Segregation (the I in SOLID)

Give each consumer a small, cohesive interface containing only what it needs, rather than one large interface that does everything.

**Why it helps:** Small interfaces are easy to implement and to fake, and a change to one capability doesn't ripple into code that never used it. A read-only source can support previews without implementing meaningless write and delete operations. Agents get a security bonus too: a tool that receives only a file reader cannot clear memory or call the model, so a misbehaving tool can do far less damage.

**Python (general application)**

```python
# BEFORE: a preview feature depends on a broad storage contract
class Storage(Protocol):
    def read(self, key: str) -> bytes: ...
    def write(self, key: str, data: bytes) -> None: ...
    def delete(self, key: str) -> None: ...

def preview(storage: Storage, key):
    return storage.read(key)


# AFTER: preview only requires reading
class Reader(Protocol):
    def read(self, key: str) -> bytes: ...

def preview(reader: Reader, key):
    return reader.read(key)
```

**Python (agent backend)**

```python
# BEFORE: every tool receives the whole agent and can touch anything
class ReadFileTool:
    name = "read_file"

    def run(self, agent: Agent, path: str) -> str:
        return agent.workspace.read(path)  # could just as easily call agent.memory.clear()


# AFTER: the tool declares the narrow capability it needs
class FileReader(Protocol):
    def read(self, path: str) -> str: ...

class ReadFileTool:
    name = "read_file"

    def __init__(self, files: FileReader):
        self.files = files

    def run(self, path: str) -> str:
        return self.files.read(path)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the component receives the whole agent store, so it is hard to reuse or test
function StopButton({ agent }: { agent: AgentStore }) {
  return <button onClick={() => agent.cancelRun()}>Stop</button>;
}

// AFTER: pass only what it needs
function StopButton({ onStop, disabled }: { onStop: () => void; disabled?: boolean }) {
  return (
    <button onClick={onStop} disabled={disabled}>
      Stop
    </button>
  );
}
```

**When NOT to use it:** Don't split an interface whose methods are always used together. If every caller of your LLM port needs both `complete()` and `stream()`, separating them only adds ceremony, and one interface per method fragments the design. Split when consumers use only a subset, or when a capability is sensitive (writes, network, payments) and should be granted deliberately.

## 2. Architectural approaches

### 2.1 Modular design, organized by capability

Split the system into modules by what they do, such as `orders`, `billing`, and `reporting`, or, in an agent, the core loop, model providers, tools, memory, API, and UI features. Each module exposes a small public API and keeps its internals private. Folders help navigation, but controlled dependencies create the actual boundaries.

**Why it helps:** Changes stay inside one module. You can move agent memory from a Python list to a vector store without touching anything else, because nothing depends on its internals. Modules also keep a growing codebase navigable: "where is the search tool?" has one obvious answer. Reaching into another module's internals or tables, by contrast, turns implementation details into accidental public contracts.

**Python (agent backend)**

```text
# BEFORE: organized by file type; everything imports everything
agent/
  main.py        # 1,200 lines: loop, prompts, tools, API routes
  utils.py       # helpers for all of the above
  models.py      # every class in the project

# AFTER: organized by capability; each package has a small public API
agent/
  core/          # agent loop + domain types (Message, ToolCall, LLMReply)
  llm/           # one adapter per provider, all implementing core's LLM port
  tools/         # registry + one module per tool
  memory/        # conversation and long-term memory stores
  prompts/       # versioned prompt templates
  api/           # HTTP and streaming endpoints (thin)
  app.py         # composition root: wires everything together
```

```python
# agent/llm/__init__.py: the package's public face; everything else is private
from .base import LLM, LLMReply, LLMError
from .factory import create_llm

__all__ = ["LLM", "LLMReply", "LLMError", "create_llm"]

# Elsewhere: import the public API, never the internals
from agent.llm import create_llm           # good
from agent.llm.openai import _parse_chunk  # reaching into internals: avoid
```

**TypeScript + React (agent UI)**

```text
# BEFORE: organized by file type
src/
  components/    # 60 components from every feature, mixed together
  hooks/
  utils/
  types.ts       # every type in the app

# AFTER: organized by feature; each feature exports from its index.ts
src/
  features/
    chat/          # components/, hooks/, api.ts, index.ts
    tool-results/  # one view per tool + the registry
    settings/
  shared/          # generic UI (Button, Modal) and the HTTP client
  app/             # routes and providers (composition root)
```

```tsx
// features/chat/index.ts: the only file other features may import from
export { ChatPage } from "./components/ChatPage";
export { useChat } from "./hooks/useChat";
export type { ChatMessage } from "./types";
```

Enforce the boundaries with tooling so they survive deadlines: import-linter for Python, and eslint-plugin-boundaries or dependency-cruiser for TypeScript. Keep dependencies pointing one way; a cycle such as `tools` importing `agent`, which imports `tools`, means neither module can evolve independently.

**When NOT to use it:** Don't jump to separately deployed services (microservices) to get modularity. A modular monolith delivers most of the benefit, while premature microservices make simple changes acquire network, deployment, and consistency concerns; split out a service only when independent deployment has a concrete benefit. For a prototype, a few well-named files are enough. Introduce capability folders when a folder feels crowded or people keep editing the same file.

### 2.2 Layered architecture

Organize code into horizontal layers, each depending only on the one below it. Presentation (API routes, CLI commands, React components) calls application (use cases such as "handle a user message"), which uses domain (core types and rules) and infrastructure (SDKs, databases, HTTP clients). Layers can live *inside* capability modules: `billing` can have its own presentation, application, and persistence code.

**Why it helps:** Layers give everyone a shared map of where code goes, which makes the flow of an operation easy to follow. UI changes stay in presentation, and business rules aren't duplicated across route handlers: a second entry point, such as a command-line tool or a Slack bot, reuses the same use case without copying SQL or business logic. It is the simplest structure that stops "everything in the route handler."

**Python (agent backend)**

```python
# BEFORE: the route handler validates, queries, calls the model, and saves
@app.post("/chat")
def chat(body: dict):
    if len(body["text"]) > 10_000:
        raise HTTPException(400)
    history = db.query(MessageRow).filter_by(cid=body["cid"]).all()
    resp = openai_client.chat.completions.create(model="gpt-4o", messages=build_messages(history, body["text"]))
    db.add(MessageRow(cid=body["cid"], text=resp.choices[0].message.content))
    db.commit()
    return {"reply": resp.choices[0].message.content}


# AFTER: each layer has one job

# presentation/routes.py: HTTP in, HTTP out
@app.post("/chat")
def chat(body: ChatRequest) -> ChatResponse:
    return ChatResponse(reply=chat_service.handle(body.cid, body.text))

# application/chat_service.py: orchestrates the use case
class ChatService:
    def __init__(self, repo: ConversationRepo, agent: Agent):
        self.repo, self.agent = repo, agent

    def handle(self, cid: str, text: str) -> str:
        validate_user_input(text)                  # domain rule
        history = self.repo.load(cid)              # infrastructure, behind an interface
        reply = self.agent.respond(history, text)
        self.repo.append(cid, text, reply)
        return reply
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the component validates, calls the API, and caches
function Composer() {
  const [text, setText] = useState("");
  const send = async () => {
    if (!text.trim() || text.length > 10_000) return alert("Invalid message");
    const res = await fetch("/api/chat", { method: "POST", body: JSON.stringify({ text }) });
    sessionStorage.setItem("lastReply", await res.text());
  };
  return (
    <>
      <textarea value={text} onChange={(e) => setText(e.target.value)} />
      <button onClick={send}>Send</button>
    </>
  );
}

// AFTER: component (presentation) -> hook (application) -> rule (domain) + API module (infrastructure)

// domain/validation.ts
export const validateMessage = (t: string): string | null =>
  t.trim() && t.length <= 10_000 ? null : "Messages must be 1 to 10,000 characters";

// api/chatApi.ts
export const postMessage = (text: string) =>
  fetch("/api/chat", { method: "POST", body: JSON.stringify({ text }) }).then((r) => r.json());

// hooks/useSendMessage.ts
export function useSendMessage() {
  const [error, setError] = useState<string | null>(null);
  const send = async (text: string) => {
    const problem = validateMessage(text);
    setError(problem);
    if (!problem) await postMessage(text);
  };
  return { send, error };
}

// components/Composer.tsx
function Composer() {
  const { send, error } = useSendMessage();
  const [text, setText] = useState("");
  return (
    <>
      <textarea value={text} onChange={(e) => setText(e.target.value)} />
      {error && <p role="alert">{error}</p>}
      <button onClick={() => send(text)}>Send</button>
    </>
  );
}
```

**When NOT to use it:** Layering alone does not make business logic independent of infrastructure. Classic layering puts infrastructure at the bottom, so the domain ends up depending on the database and the vendor SDK; where swapping matters, fix that with hexagonal's inward-pointing dependencies (§2.3). Avoid "lasagna code" too: layers that only forward calls add files without adding value, and small apps and scripts often need just two layers (UI and logic) or a few functions.

### 2.3 Hexagonal architecture (ports and adapters) and Clean Architecture

Put your core logic (the agent loop, policies, use cases, domain types) at the center, free of framework and vendor imports. The two approaches overlap:

- **Hexagonal architecture** connects the application to outside systems through *ports*, interfaces the core defines for what it needs (`LLM`, `MemoryStore`, `ToolRunner`, `EventSink`), and *adapters*, technology-specific implementations that plug into them ([Alistair Cockburn's original description](https://alistair.cockburn.us/hexagonal-architecture)).
- **Clean Architecture** draws the same idea as concentric rings, with one rule: source dependencies point inward only, toward business rules and use cases ([Robert Martin's original description](https://blog.cleancoder.com/uncle-bob/2012/08/13/the-clean-architecture.html)).

&#91;embedded content: ports and adapters around an agent core\]

Every arrow is a source dependency: adapters import the core, and the core imports no adapter. At runtime the core still calls out through its ports, but it only knows the interfaces it owns.

**Why it helps:** The parts most likely to change all sit on the outside: model vendors, vector databases, web frameworks, and transports (REST today, WebSockets tomorrow). You can replace any of them, or add a second way to drive the core such as a CLI or a Slack bot, without touching the core. The core can also be tested in milliseconds with in-memory fakes.

**Python (general application)** — a port can be as small as a function:

```python
# BEFORE: the business calculation depends on a database library
from vendor_db import OrderTable

def order_total(order_id):
    return sum(row.price_cents for row in OrderTable.items(order_id))


# AFTER: core.py has no database dependency
def order_total(order_id, read_prices):      # read_prices is an output port
    return sum(read_prices(order_id))

# database_adapter.py
def sql_prices(order_id):                     # an adapter for that port
    return [row.price_cents for row in OrderTable.items(order_id)]

# Startup connects the parts
total = order_total("order-123", sql_prices)

# The same core runs without a database
assert order_total("test-order", lambda _: [100, 200]) == 300
```

**Python (agent backend)**

```python
# BEFORE: the core imports the web framework, the database driver, and the vendor SDK
from fastapi import Request
from openai import OpenAI
import psycopg

async def handle(request: Request):
    body = await request.json()
    conn = psycopg.connect(DB_URL)
    rows = conn.execute("SELECT role, content FROM messages WHERE cid = %s", (body["cid"],)).fetchall()
    history = [{"role": r[0], "content": r[1]} for r in rows]
    reply = OpenAI().chat.completions.create(model="gpt-4o", messages=history + [body["message"]])
    ...


# AFTER: the core defines ports; adapters live outside and depend inward

# core/ports.py (no third-party imports)
class MemoryStore(Protocol):
    def load(self, conversation_id: str) -> list[Message]: ...
    def append(self, conversation_id: str, message: Message) -> None: ...

# core/agent.py (pure logic; depends only on ports such as LLM and MemoryStore)
class Agent:
    def __init__(self, llm: LLM, memory: MemoryStore, tools: ToolRegistry): ...
    def respond(self, conversation_id: str, text: str) -> str: ...

# adapters/postgres_memory.py (depends on the core, never the reverse)
class PostgresMemory:
    def load(self, conversation_id: str) -> list[Message]: ...
    def append(self, conversation_id: str, message: Message) -> None: ...

# adapters/http.py (FastAPI is one way to drive the core; a CLI or Slack bot is another)
@app.post("/conversations/{cid}/messages")
def post_message(cid: str, body: UserInput) -> AgentResponse:
    return AgentResponse(text=agent.respond(cid, body.text))
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the component knows URLs, the provider's wire format, and storage
function Chat({ cid }: { cid: string }) {
  const [text, setText] = useState("");
  useEffect(() => {
    const es = new EventSource(`/api/stream?cid=${cid}`);
    es.onmessage = (e) => {
      const data = JSON.parse(e.data);
      if (data.type === "content_block_delta") setText((t) => t + data.delta.text); // vendor format
    };
    localStorage.setItem("lastConversation", cid);
    return () => es.close();
  }, [cid]);
  return <MessageText text={text} />;
}

// AFTER: the UI depends on a port; adapters translate the outside world

// core/ports.ts
export type AgentEvent =
  | { type: "text"; delta: string }
  | { type: "tool_call"; name: string }
  | { type: "done" };

export interface AgentApi {
  streamReply(cid: string, onEvent: (e: AgentEvent) => void): () => void; // returns unsubscribe
}

// adapters/sseAgentApi.ts: the only file that knows the wire format
export const sseAgentApi: AgentApi = {
  streamReply(cid, onEvent) {
    const es = new EventSource(`/api/stream?cid=${cid}`);
    es.onmessage = (e) => onEvent(toAgentEvent(JSON.parse(e.data)));
    return () => es.close();
  },
};

// ui/Chat.tsx: no URLs, no wire formats
function Chat({ cid }: { cid: string }) {
  const api = useAgentApi(); // injected through context (§3.1)
  const [text, setText] = useState("");
  useEffect(
    () =>
      api.streamReply(cid, (e) => {
        if (e.type === "text") setText((t) => t + e.delta);
      }),
    [api, cid]
  );
  return <MessageText text={text} />;
}
```

As the application grows, define each port's input, output, and error contract explicitly (§1.5), not just its method names.

**When NOT to use it:** Full hexagonal layering (ports for everything, separate models and mappers between layers) is heavy for a prototype, a small single-purpose agent, or a straightforward data-entry app. Apply it selectively: ports around external, volatile things (model provider, storage, third-party APIs) and none around stable internals. Delete any layer that only forwards calls without adding logic or protection. And keep expectations realistic: ports make a database swap *possible*, but replacing a database still requires real query and data-migration work.

### 2.4 Plugin systems

Publish a stable contract for a capability (for a tool: its name, description, argument schema, and run function), then let extensions implement it and register with the host without changing the core. Discovery can come from a folder, package entry points ([PyPA's plugin guide](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/)), a config file, or a protocol such as MCP (Model Context Protocol) servers.

**Why it helps:** Tools are the fastest-growing part of most agents, and exporters, integrations, and report types play the same role in other applications. With a plugin contract, adding one means shipping a new package or connecting a new MCP server, with no core edits and no merge conflicts. Separate teams, or third parties, can own their extensions independently.

**Python (agent backend)**

```python
# BEFORE: the core hardcodes every tool it knows about
from tools.search import search
from tools.calendar import create_event
from tools.email import send_email

TOOLS = {"search": search, "create_event": create_event, "send_email": send_email}


# AFTER: a contract plus discovery; the core never lists tools by name

# agent/tools/base.py: the plugin contract (the §1.6 Tool plus typed args from §1.8)
class Tool(Protocol):
    name: str
    description: str
    args_model: type[BaseModel]
    def run(self, args: BaseModel) -> str: ...

# Any installed package can contribute tools in its pyproject.toml:
#   [project.entry-points."myagent.tools"]
#   weather = "weather_plugin:WeatherTool"

from importlib.metadata import entry_points

def load_tools() -> ToolRegistry:
    registry = ToolRegistry()
    for ep in entry_points(group="myagent.tools"):
        registry.register(ep.load()())
    return registry
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the settings page hardcodes every tool's UI
function ToolSettings() {
  return (
    <>
      <SearchSettings />
      <CalendarSettings />
      <EmailSettings />
    </>
  );
}

// AFTER: each plugin ships a manifest; the UI renders whatever is registered
export interface ToolPlugin {
  id: string;
  label: string;
  SettingsPanel?: React.ComponentType;
  ResultView?: React.ComponentType<{ data: unknown }>;
}

const plugins: ToolPlugin[] = [];
export function registerPlugin(plugin: ToolPlugin) {
  plugins.push(plugin);
}

function ToolSettings() {
  return (
    <>
      {plugins.map(({ id, label, SettingsPanel }) =>
        SettingsPanel ? (
          <section key={id}>
            <h3>{label}</h3>
            <SettingsPanel />
          </section>
        ) : null
      )}
    </>
  );
}

// plugins/weather/index.ts
registerPlugin({ id: "weather", label: "Weather", SettingsPanel: WeatherSettings, ResultView: WeatherCard });
```

The loaders above only illustrate discovery. A production plugin system must also handle contract versioning, duplicate names, dependency compatibility, load failures (one broken plugin should not stop the host from starting), and lifecycle (startup, shutdown, reload).

**When NOT to use it:** A full plugin system is a public contract you must keep stable. It pays off when third parties or several teams add extensions and release them independently; when one team owns every implementation and ships them together, a simple registry (§3.4) or a dictionary of strategies (§3.3) is enough. Third-party plugins run with your agent's permissions, so sandbox them or isolate them behind a process boundary such as an MCP server.

## 3. Design patterns that create extension points

### 3.1 Dependency Injection (with a composition root)

Instead of a class creating its own dependencies (`self.llm = OpenAILLM()`), they are passed in, usually as constructor parameters or plain function arguments ([Martin Fowler on Dependency Injection](https://martinfowler.com/articles/injection.html)). One place at startup, the *composition root*, builds the real objects and wires them together.

**Why it helps:** DI is the mechanism that makes dependency inversion (§1.4) practical. Business logic no longer knows construction details or configuration, so swapping a provider becomes a one-line change in the composition root, and you can run two configurations side by side, for example to A/B test two models. Tests pass fakes directly, with no monkeypatching.

**Python (agent backend)**

```python
# BEFORE: hidden dependencies created inside; impossible to swap or fake
class ResearchAgent:
    def __init__(self):
        self.llm = OpenAILLM(api_key=os.environ["OPENAI_API_KEY"])
        self.search = WebSearchClient()
        self.memory = RedisMemory("redis://prod:6379")


# AFTER: dependencies are explicit parameters...
class ResearchAgent:
    def __init__(self, llm: LLM, search: Search, memory: MemoryStore):
        self.llm, self.search, self.memory = llm, search, memory

# ...and one composition root wires the real ones (app.py)
def build_agent(settings: Settings) -> ResearchAgent:
    return ResearchAgent(
        llm=create_llm(settings.llm_provider, settings.model),
        search=WebSearchClient(api_key=settings.search_api_key),
        memory=RedisMemory(settings.redis_url),
    )

# Tests wire fakes the same way
agent = ResearchAgent(llm=FakeLLM(), search=FakeSearch(), memory=InMemoryStore())
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the hook imports a concrete client, so tests must mock modules
import { httpAgentClient } from "../api/httpAgentClient";

export function useAgent() {
  return { ask: (q: string) => httpAgentClient.ask(q) };
}

// AFTER: inject through React context; the app root decides the implementation
const AgentClientContext = createContext<AgentClient | null>(null);

export function AgentClientProvider({ client, children }: { client: AgentClient; children: ReactNode }) {
  return <AgentClientContext.Provider value={client}>{children}</AgentClientContext.Provider>;
}

export function useAgentClient(): AgentClient {
  const client = useContext(AgentClientContext);
  if (!client) throw new Error("useAgentClient must be used inside <AgentClientProvider>");
  return client;
}

// main.tsx: the composition root
root.render(
  <AgentClientProvider client={new HttpAgentClient(config.apiUrl)}>
    <App />
  </AgentClientProvider>
);

// Tests and Storybook use the same seam
render(
  <AgentClientProvider client={new FakeAgentClient(["Hello!"])}>
    <ChatPage />
  </AgentClientProvider>
);
```

**When NOT to use it:** You rarely need a DI framework or container in Python or React; constructor parameters and React context cover almost everything, and containers add magic that hides the wiring. Don't inject stable, side-effect-free things such as pure helpers and constants. If a constructor needs eight or more dependencies, the class has too many responsibilities (§1.3), and a fancier injector won't fix that.

### 3.2 Adapter

An adapter wraps an external API so it looks like the interface your code expects. Each model provider, vector database, or third-party API gets its own adapter that translates between its format and yours, including its errors.

**Why it helps:** Vendor formats (message shapes, tool-call formats, streaming events, error types) are the most volatile thing in an agent. Adapters confine that volatility to one file per vendor. When a provider changes its API or you add a new one, you touch one adapter, and the loop, memory, and UI never see vendor types.

**Python (agent backend)**

```python
# BEFORE: each provider's format leaks into the agent loop
resp = client.messages.create(model=MODEL, max_tokens=1024, messages=msgs, tools=tools)
for block in resp.content:
    if block.type == "tool_use":                       # Anthropic's format...
        run_tool(block.name, block.input)

# ...and elsewhere, for the other provider
for call in resp.choices[0].message.tool_calls or []:   # ...OpenAI's format
    run_tool(call.function.name, json.loads(call.function.arguments))


# AFTER: one adapter per vendor translates into your own types (§1.5)
class AnthropicLLM:  # implements the LLM port from §1.4
    def __init__(self, client: anthropic.Anthropic, model: str):
        self.client, self.model = client, model

    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMReply:
        try:
            resp = self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                messages=[to_anthropic_message(m) for m in messages],
                tools=[to_anthropic_tool(t) for t in tools or []],
            )
        except anthropic.RateLimitError as e:   # checked first: it subclasses APIError
            raise LLMRateLimited(str(e)) from e
        except anthropic.APIError as e:
            raise LLMError(str(e)) from e       # vendor errors never escape
        return LLMReply(
            text="".join(b.text for b in resp.content if b.type == "text"),
            tool_calls=[ToolCall(b.id, b.name, b.input) for b in resp.content if b.type == "tool_use"],
            usage=Usage(resp.usage.input_tokens, resp.usage.output_tokens),
        )
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the UI renders whatever wire format the backend happens to send
{data.content.map((block: any, i: number) =>
  block.type === "tool_use" ? <ToolChip key={i} name={block.name} /> : <p key={i}>{block.text}</p>
)}

// AFTER: an adapter at the API boundary maps wire data to UI-friendly view models

// api/adapters.ts
export type UiPart =
  | { kind: "text"; text: string }
  | { kind: "tool"; toolName: string; status: "running" | "done" };

export function toUiParts(wire: WireMessage): UiPart[] {
  return wire.parts.map((p): UiPart =>
    p.type === "tool_call"
      ? { kind: "tool", toolName: p.name, status: p.result ? "done" : "running" }
      : { kind: "text", text: p.text }
  );
}

// components/AssistantMessage.tsx: knows only UiPart
function AssistantMessage({ parts }: { parts: UiPart[] }) {
  return (
    <>
      {parts.map((p, i) =>
        p.kind === "tool" ? <ToolChip key={i} name={p.toolName} status={p.status} /> : <p key={i}>{p.text}</p>
      )}
    </>
  );
}
```

**When NOT to use it:** If you will only ever use one provider and its SDK types are clean, a thin adapter can be pure overhead, though for models it usually pays off for testing alone. Don't build a universal adapter that exposes every feature of every provider; expose what your code uses and grow it as needed. A multi-provider library (such as LiteLLM in Python or the Vercel AI SDK in TypeScript) can save work, but wrap it behind your own port too, so the library itself stays swappable. An adapter changes the interface; a wrapper that keeps the same interface is a decorator (§3.5).

### 3.3 Strategy

A strategy is one interchangeable way of doing a job, behind a shared interface. The caller picks a strategy (from config, a user setting, or an experiment) and uses it without knowing which one it got. It is the most common way to apply Open/Closed (§1.6), and in Python and TypeScript a plain function is often the whole strategy.

**Why it helps:** Applications are full of policies you will keep tuning. In an agent: which model handles a request, how history is trimmed to fit the context window, how retrieved documents are ranked, when a tool call needs approval. As strategies, a new policy is a new function or class you can test alone and A/B test against the old one, instead of another branch inside the workflow. The memory parts in §1.7 are strategies too.

**Python (general application)**

```python
# BEFORE: the workflow contains every pricing algorithm
def shipping_cost(weight_kg, service):
    if service == "standard":
        return 500 + 100 * weight_kg
    if service == "express":
        return 1000 + 200 * weight_kg
    raise ValueError(service)


# AFTER: algorithms are interchangeable strategies, here plain functions
def standard(weight_kg):
    return 500 + 100 * weight_kg

def express(weight_kg):
    return 1000 + 200 * weight_kg

def shipping_cost(weight_kg, pricing_strategy):
    return pricing_strategy(weight_kg)

cost = shipping_cost(2, express)
```

**Python (agent backend)**

```python
# BEFORE: every routing rule and experiment piles into one function
def pick_model(task: Task) -> LLM:
    if task.user.plan == "free":
        return fast_llm
    if task.experiment == "strong-model-for-all":
        return smart_llm
    if task.needs_tools or len(task.prompt) > 20_000:
        return smart_llm
    return fast_llm


# AFTER: each policy is a small class behind one interface
# (classes here, because each carries configuration)
class ModelRouter(Protocol):
    def choose(self, task: Task) -> LLM: ...

class Fixed:
    def __init__(self, llm: LLM):
        self.llm = llm

    def choose(self, task: Task) -> LLM:
        return self.llm

class EscalateHardTasks:
    def __init__(self, cheap: LLM, strong: LLM, max_chars: int = 20_000):
        self.cheap, self.strong, self.max_chars = cheap, strong, max_chars

    def choose(self, task: Task) -> LLM:
        if task.needs_tools or len(task.prompt) > self.max_chars:
            return self.strong
        return self.cheap

class Agent:
    def __init__(self, router: ModelRouter, tools: ToolRegistry):
        self.router, self.tools = router, tools

    def run(self, task: Task) -> str:
        llm = self.router.choose(task)  # the loop never knows which policy is active
        ...

# Plans and experiments differ by one argument in the composition root (§3.1)
free_agent = Agent(router=Fixed(fast_llm), tools=tools)
pro_agent = Agent(router=EscalateHardTasks(cheap=fast_llm, strong=smart_llm), tools=tools)
trial_agent = Agent(router=Fixed(smart_llm), tools=tools)  # the "strong model for all" experiment
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: approval rules are tangled into the component and grow with every new mode
function ToolCallCard({ call, mode, onRun }: { call: PendingToolCall; mode: string; onRun: () => void }) {
  const needsApproval =
    mode === "cautious" ||
    (mode === "balanced" && ["send_email", "delete_file"].includes(call.tool)) ||
    (mode === "balanced" && call.estimatedCostUsd > 1);
  return needsApproval ? <ApproveDialog call={call} onApprove={onRun} /> : <AutoRun call={call} onRun={onRun} />;
}

// AFTER: each approval mode is a strategy object; the card just asks it.
// (The backend still enforces permissions; the policy only decides when the UI asks.)
export interface ApprovalPolicy {
  label: string;
  needsApproval(call: PendingToolCall): boolean;
}

export const alwaysAsk: ApprovalPolicy = {
  label: "Ask before every tool",
  needsApproval: () => true,
};

export const askForRisky = (riskyTools: Set<string>, maxCostUsd = 1): ApprovalPolicy => ({
  label: "Ask before risky or costly tools",
  needsApproval: (call) => riskyTools.has(call.tool) || call.estimatedCostUsd > maxCostUsd,
});

export const neverAsk: ApprovalPolicy = {
  label: "Run tools without asking",
  needsApproval: () => false,
};

function ToolCallCard({ call, policy, onRun }: { call: PendingToolCall; policy: ApprovalPolicy; onRun: () => void }) {
  return policy.needsApproval(call)
    ? <ApproveDialog call={call} onApprove={onRun} />
    : <AutoRun call={call} onRun={onRun} />;
}

// The settings menu lists the strategies; adding a mode never touches ToolCallCard
export const approvalPolicies = [alwaysAsk, askForRisky(new Set(["send_email", "delete_file"])), neverAsk];
```

**When NOT to use it:** A small, stable conditional with two cases reads better as an if/else than as an interface plus classes. Introduce strategies when algorithms vary independently, repeat across workflows, or need separate testing (§1.2). Use a plain function by default, and a class or object only when the strategy carries configuration or, as above, a label. When strategies must be chosen by name from config, pair them with a registry (§3.4) instead of a new if/elif.

### 3.4 Factory + Registry

A factory is the one function that knows how to build and configure the right object from a name in config, so consumers receive a ready-to-use dependency. A registry is the lookup table behind it, so supporting a new kind means registering one builder instead of editing the factory.

**Why it helps:** Config says `llm_provider: anthropic`, and something must turn that string into an `AnthropicLLM` with the right client and model. When that construction logic is copied into the API server, the worker, and the eval script, the copies drift. One factory gives you one place to add a provider, one place to validate config at startup, and one clear error listing the valid choices. It is what `create_llm` in §3.1 does.

**Python (agent backend)**

```python
# BEFORE: the same if/elif is copied into the API server, the worker, and the eval script
if settings.llm_provider == "anthropic":
    llm = AnthropicLLM(anthropic.Anthropic(), settings.model)
elif settings.llm_provider == "openai":
    llm = OpenAILLM(openai.OpenAI(), settings.model)
else:
    raise ValueError(settings.llm_provider)
# ...and the worker's copy never learned about "openai"


# AFTER: agent/llm/factory.py, one factory backed by a registry of builders
LLMBuilder = Callable[[str], LLM]
_BUILDERS: dict[str, LLMBuilder] = {}

def llm_provider(name: str) -> Callable[[LLMBuilder], LLMBuilder]:
    """Decorator: register a builder under the name used in config."""
    def register(builder: LLMBuilder) -> LLMBuilder:
        _BUILDERS[name] = builder
        return builder
    return register

def create_llm(provider: str, model: str) -> LLM:
    builder = _BUILDERS.get(provider)
    if builder is None:
        raise ConfigError(f"Unknown llm_provider {provider!r}; expected one of {sorted(_BUILDERS)}")
    return builder(model)

# agent/llm/anthropic.py: each adapter registers itself next to its code
@llm_provider("anthropic")
def _build_anthropic(model: str) -> LLM:
    return AnthropicLLM(anthropic.Anthropic(), model)  # the SDK reads ANTHROPIC_API_KEY

# agent/llm/fake.py
@llm_provider("fake")
def _build_fake(model: str) -> LLM:
    return FakeLLM()  # local UI work and demos with no API key

# agent/llm/__init__.py imports every adapter module so the registrations run:
#   from . import anthropic, openai, fake
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: construction rules are repeated in main.tsx, Storybook, and the e2e harness
const client =
  import.meta.env.MODE === "test"
    ? new FakeAgentClient(["Hello!"])
    : config.realtime
      ? new WsAgentClient(config.wsUrl)
      : new HttpAgentClient(config.apiUrl);

// AFTER: one factory; Record<ClientKind, ...> makes the compiler demand a builder for every kind
type ClientKind = "http" | "websocket" | "fake";

const clientBuilders: Record<ClientKind, (cfg: AppConfig) => AgentClient> = {
  http: (cfg) => new HttpAgentClient(cfg.apiUrl),
  websocket: (cfg) => new WsAgentClient(cfg.wsUrl),
  fake: () => new FakeAgentClient(["Hi! I'm a demo agent."]),
};

export function createAgentClient(cfg: AppConfig): AgentClient {
  return clientBuilders[cfg.clientKind](cfg); // clientKind was validated when config loaded (§4.2)
}

// main.tsx, Storybook, and the e2e harness all call the same factory with different config
root.render(
  <AgentClientProvider client={createAgentClient(config)}>
    <App />
  </AgentClientProvider>
);
```

**When NOT to use it:** With one implementation and a simple, stable constructor, call it directly; wrapping every constructor in a factory adds indirection. A small, closed set that rarely grows is fine as a single match or switch in one place; the registry pays off when kinds are added often, or by plugins (§2.4). Keep factories next to the composition root so dependencies stay visible. Self-registering decorators only run when their module is imported, so keep an explicit import list (as above) or use entry points; otherwise you get "unknown provider" errors that depend on import order. Skip abstract-factory class hierarchies: a dict of functions does the job.

### 3.5 Decorator / Middleware

A decorator wraps an object, implements the *same* interface, and adds behavior before or after it delegates to the wrapped object. Stack several and you have middleware: retries, caching, rate limits, timing, tracing, and guardrails, each in its own small class. Python's `@decorator` syntax applies the same idea to a single function.

**Why it helps:** Cross-cutting behavior otherwise gets copy-pasted into every adapter and tool, and each copy ends up slightly different. As wrappers, each behavior is written and tested once and works with every provider, including ones you add later. You add, remove, or reorder behaviors in the composition root without touching the agent or the adapters.

**Python (agent backend)**

```python
# BEFORE: retries and timing are copy-pasted into every adapter, and the copies differ
class AnthropicLLM:
    def complete(self, messages, tools=None) -> LLMReply:
        for attempt in range(3):
            try:
                start = time.monotonic()
                reply = self._call_api(messages, tools)
                log.info("anthropic call took %.2fs", time.monotonic() - start)
                return reply
            except anthropic.RateLimitError:
                time.sleep(2 ** attempt)
        raise LLMError("gave up")
# OpenAILLM has its own copy, which retries five times and never logs


# AFTER: each behavior is a wrapper that is itself an LLM
class RetryingLLM:
    def __init__(self, inner: LLM, attempts: int = 3, base_delay: float = 1.0):
        self.inner, self.attempts, self.base_delay = inner, attempts, base_delay

    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMReply:
        for attempt in range(self.attempts - 1):
            try:
                return self.inner.complete(messages, tools)
            except LLMRateLimited:  # the LLMError subclass from §1.5, raised by adapters (§3.2)
                time.sleep(self.base_delay * 2 ** attempt)
        return self.inner.complete(messages, tools)  # last attempt: errors propagate

class TimedLLM:
    def __init__(self, inner: LLM, log: logging.Logger):
        self.inner, self.log = inner, log

    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMReply:
        start = time.monotonic()
        try:
            return self.inner.complete(messages, tools)
        finally:
            self.log.info("llm.complete took %.2fs", time.monotonic() - start)

# Composition root: the stack is explicit, and it works for every provider
llm = TimedLLM(RetryingLLM(create_llm(settings.llm_provider, settings.model)), log)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the HTTP client mixes transport with retries and analytics
class HttpAgentClient implements AgentClient {
  constructor(private url: string) {}

  async ask(question: string): Promise<string> {
    const started = performance.now();
    for (let attempt = 0; attempt < 3; attempt++) {
      const res = await fetch(`${this.url}/ask`, { method: "POST", body: JSON.stringify({ question }) });
      if (res.status === 429) {
        await sleep(1000 * 2 ** attempt);
        continue;
      }
      analytics.track("ask", { ms: performance.now() - started });
      return (await res.json()).answer;
    }
    throw new Error("Agent is busy");
  }
}

// AFTER: the client only does HTTP; behaviors wrap any AgentClient
type Middleware = (next: AgentClient) => AgentClient;

export const withRetry = (attempts = 3): Middleware => (next) => ({
  async ask(question) {
    for (let i = 1; i < attempts; i++) {
      try {
        return await next.ask(question);
      } catch (err) {
        if (!isRetryable(err)) throw err;
        await sleep(500 * 2 ** i);
      }
    }
    return next.ask(question); // last attempt: errors propagate
  },
});

export const withTiming = (track: (ms: number) => void): Middleware => (next) => ({
  async ask(question) {
    const start = performance.now();
    try {
      return await next.ask(question);
    } finally {
      track(performance.now() - start);
    }
  },
});

export const applyMiddleware = (client: AgentClient, ...layers: Middleware[]): AgentClient =>
  layers.reduceRight((inner, layer) => layer(inner), client);

// main.tsx: outermost first; the same stack wraps the WebSocket and fake clients
const client = applyMiddleware(
  new HttpAgentClient(config.apiUrl),
  withTiming((ms) => analytics.track("ask", { ms })),
  withRetry(3),
);
```

**When NOT to use it:** If only one implementation needs a behavior, put it there. Order matters (should timing include retries? should a cache sit outside the retry?), so keep stacks short and build them in one place. Don't re-implement what you already have: the Anthropic and OpenAI Python SDKs retry by default (`max_retries`), so your own retry layer on top multiplies attempts unless you set theirs to 0. Libraries such as tenacity, TanStack Query, and OpenTelemetry's auto-instrumentation already cover many common wrappers. And a wrapper that changes the interface is an adapter (§3.2), not a decorator.

### 3.6 Observer (events)

A publisher announces events, such as "text edited", "tool started", or "model replied", without knowing who is listening. Observers subscribe to the events they care about and react. The publisher and the observers never import each other.

**Why it helps:** Many features want to react to the same facts. An agent run produces progress for the UI stream, usage for dashboards, alerts, traces, and eval capture. With events, each new consumer is a new subscriber and the publisher stays the same size. If the publisher isolates handler failures, consumers also fail in isolation, so a broken alerting handler can't crash a run.

**Python (general application)** — the minimal form is a list of callables:

```python
# BEFORE: the editing code knows every reaction
def edit_text(document, text):
    document.text = text
    redraw(text)
    update_word_count(text)


# AFTER: a minimal synchronous Observer
def edit_text(document, text, listeners):
    document.text = text
    for listener in tuple(listeners):  # a snapshot, so a listener can unsubscribe safely
        listener(text)                 # note: here, one listener's exception stops the rest

listeners = [redraw, update_word_count]
edit_text(document, "Hello", listeners)
```

**Python (agent backend)**

```python
# BEFORE: every consumer adds lines to the loop, and the loop imports all of them
def run(self, task: Task) -> str:
    for _ in range(self.max_steps):
        reply = self.llm.complete(history, self.tool_specs)
        usage_dashboard.record(task.user_id, reply.usage)
        for call in reply.tool_calls:
            websocket.send_json({"type": "tool_started", "tool": call.name})
            result = self.tools.execute(call.name, call.args)
            websocket.send_json({"type": "tool_finished", "tool": call.name})
            slack_alerts.maybe_alert(call, result)  # added last week; it has crashed runs twice
        ...


# AFTER: the loop publishes typed events; consumers subscribe
@dataclass(frozen=True)
class ModelReplied:
    run_id: str
    usage: Usage

@dataclass(frozen=True)
class ToolStarted:
    run_id: str
    tool: str

@dataclass(frozen=True)
class ToolFinished:
    run_id: str
    tool: str
    ok: bool

AgentEvent = ModelReplied | ToolStarted | ToolFinished

class EventBus:
    def __init__(self) -> None:
        self._handlers: list[Callable[[AgentEvent], None]] = []

    def subscribe(self, handler: Callable[[AgentEvent], None]) -> None:
        self._handlers.append(handler)

    def publish(self, event: AgentEvent) -> None:
        for handler in tuple(self._handlers):  # handlers run in subscription order
            try:
                handler(event)
            except Exception:
                log.exception("event handler failed")  # a broken listener never breaks the run

# In the loop: one line per fact, whoever is listening
self.events.publish(ToolStarted(run.id, call.name))

# Composition root: new consumers plug in without touching the loop
bus.subscribe(ui_stream.on_event)
bus.subscribe(usage_dashboard.on_event)
bus.subscribe(slack_alerts.on_event)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: one stream handler knows every feature that cares about the run
source.onmessage = (e) => {
  const ev = JSON.parse(e.data);
  if (ev.type === "token") setTranscript((t) => t + ev.payload.text);
  if (ev.type === "tool_started") setActiveTools((ts) => [...ts, ev.payload.tool]);
  if (ev.type === "tool_finished") setActiveTools((ts) => ts.filter((t) => t !== ev.payload.tool));
  if (ev.type === "usage") setCost((c) => c + ev.payload.costUsd); // each new widget edits this handler
};

// AFTER: a typed event bus; each feature subscribes to what it needs
type AgentEvents = {
  token: { text: string };
  tool_started: { tool: string };
  tool_finished: { tool: string; ok: boolean };
  usage: { costUsd: number };
};

export class AgentEventBus {
  private handlers = new Map<keyof AgentEvents, Set<(payload: any) => void>>();

  on<K extends keyof AgentEvents>(type: K, handler: (payload: AgentEvents[K]) => void): () => void {
    if (!this.handlers.has(type)) this.handlers.set(type, new Set());
    this.handlers.get(type)!.add(handler);
    return () => {
      this.handlers.get(type)!.delete(handler);
    };
  }

  emit<K extends keyof AgentEvents>(type: K, payload: AgentEvents[K]): void {
    for (const handler of [...(this.handlers.get(type) ?? [])]) {
      try {
        handler(payload);
      } catch (err) {
        console.error(`handler for "${String(type)}" failed`, err); // one widget can't break the others
      }
    }
  }
}

// api/stream.ts: the only code that touches the wire format
source.onmessage = (e) => {
  const ev = parseAgentEvent(e.data); // validated at the boundary (§4.2)
  if (ev) bus.emit(ev.type, ev.payload);
};

// features/cost/CostMeter.tsx: a new widget subscribes; nothing else changes
function CostMeter() {
  const bus = useAgentEventBus(); // provided through context, like the client in §3.1
  const [cost, setCost] = useState(0);
  useEffect(() => bus.on("usage", (e) => setCost((c) => c + e.costUsd)), [bus]);
  return <span>${cost.toFixed(4)}</span>;
}
```

**Decide the semantics explicitly.** Every observer mechanism must answer four questions: what happens when a listener raises (stop the rest, or log and continue), in what order listeners run, whether a listener can unsubscribe during a publish (iterate over a snapshot), and whether delivery must survive a crash. An in-process callback list provides no durable delivery guarantee.

**When NOT to use it:** Don't route mandatory, ordered business steps through events. If a run is wrong when a handler fails (saving the conversation, enforcing a spending limit), call that code directly so failures surface. Events hide control flow, since "what happens after a tool finishes?" now needs a search, so with one or two consumers direct calls are clearer. Anything that must not be missed, such as billing, needs a durable queue. Small libraries like blinker (Python) and mitt (TypeScript) save you writing the bus.

### 3.7 State machine

A state machine names every state something can be in and the moves allowed between them. Code asks to move to a new state instead of flipping flags, and an illegal move fails loudly.

**Why it helps:** An agent run passes through many states: thinking, calling a tool, waiting for approval, done, failed, cancelled. Tracked as booleans, every new feature (approval, cancel, pause) multiplies the combinations, and impossible ones, such as done *and* awaiting approval, become bugs. With an explicit machine, a new state is one entry in a table, and because the state is a stored value, a run can survive a restart and resume.

**Python (agent backend)**

```python
# BEFORE: independent flags; nobody can list which combinations are legal
@dataclass
class Run:
    is_running: bool = False
    is_waiting_for_approval: bool = False
    is_cancelled: bool = False
    is_done: bool = False

def approve(run: Run) -> None:
    if run.is_waiting_for_approval and not run.is_cancelled:  # ...and if is_done?
        run.is_waiting_for_approval = False
        run.is_running = True


# AFTER: one state value and an explicit table of legal moves
class RunState(StrEnum):
    THINKING = "thinking"
    AWAITING_APPROVAL = "awaiting_approval"
    CALLING_TOOL = "calling_tool"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

S = RunState
TRANSITIONS: dict[RunState, set[RunState]] = {
    S.THINKING:          {S.CALLING_TOOL, S.AWAITING_APPROVAL, S.DONE, S.FAILED, S.CANCELLED},
    S.AWAITING_APPROVAL: {S.CALLING_TOOL, S.THINKING, S.CANCELLED},  # approved / rejected / cancelled
    S.CALLING_TOOL:      {S.THINKING, S.FAILED, S.CANCELLED},
    S.DONE: set(), S.FAILED: set(), S.CANCELLED: set(),               # final states
}

class IllegalTransition(Exception): ...

@dataclass
class Run:
    id: str
    state: RunState = RunState.THINKING

    def move_to(self, new: RunState) -> None:
        if new not in TRANSITIONS[self.state]:
            raise IllegalTransition(f"{self.state} -> {new}")
        self.state = new

def approve(run: Run) -> None:
    run.move_to(RunState.CALLING_TOOL)  # raises if the run was cancelled or already finished

# Adding PAUSED is one enum member plus its row. The state is a plain string you can
# store, so a run awaiting approval survives a deploy and resumes later.
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: four independent values allow 16 combinations, most of them nonsense
const [isLoading, setIsLoading] = useState(false);
const [isAwaitingApproval, setIsAwaitingApproval] = useState(false);
const [error, setError] = useState<string | null>(null);
const [answer, setAnswer] = useState<string | null>(null);
// The spinner, approval dialog, and error banner can all render at once

// AFTER: a discriminated union makes impossible states unrepresentable
type RunView =
  | { status: "idle" }
  | { status: "thinking" }
  | { status: "awaiting_approval"; call: PendingToolCall }
  | { status: "done"; answer: string }
  | { status: "failed"; error: string };

type RunAction =
  | { type: "submitted" }
  | { type: "approval_requested"; call: PendingToolCall }
  | { type: "approved" }
  | { type: "finished"; answer: string }
  | { type: "errored"; error: string };

export function runReducer(state: RunView, action: RunAction): RunView {
  switch (action.type) {
    case "submitted":
      return state.status === "thinking" || state.status === "awaiting_approval" ? state : { status: "thinking" };
    case "approval_requested":
      return state.status === "thinking" ? { status: "awaiting_approval", call: action.call } : state;
    case "approved":
      return state.status === "awaiting_approval" ? { status: "thinking" } : state;
    case "finished":
      return state.status === "thinking" ? { status: "done", answer: action.answer } : state;
    case "errored":
      return { status: "failed", error: action.error };
  }
}

function RunPanel() {
  const [run, dispatch] = useReducer(runReducer, { status: "idle" });
  switch (run.status) {
    case "idle":
      return <Composer onSubmit={() => dispatch({ type: "submitted" })} />;
    case "thinking":
      return <Spinner />;
    case "awaiting_approval":
      return <ApproveDialog call={run.call} onApprove={() => dispatch({ type: "approved" })} />;
    case "done":
      return <Answer text={run.answer} />;
    case "failed":
      return <ErrorBanner message={run.error} />;
  }
}
```

**When NOT to use it:** Something with two states is a boolean. A straight sequence of steps (load, process, save) is a function with three calls, not a machine. An enum plus a transition table, or a reducer like the one above, covers most agent runs; reach for a library such as XState (TypeScript) or transitions (Python) only when you need nested or parallel states, timers, or generated diagrams.

## 4. Practices that make change safe

### 4.1 Automated tests with fakes, plus evals

Tests check that your code does what you meant; evals check that an agent still behaves well. Good tests describe observable behavior, the promised result, so they survive changes to the implementation. Unit tests swap the model for a scripted fake, so they run in milliseconds and give the same result every time; evals run the real model on a fixed set of cases and score the results.

**Why it helps:** Every refactor in this guide is only safe if something tells you within minutes that behavior didn't change. Fakes let you test the loop, tools, error handling, and UI without API keys, cost, or flakiness. Evals catch what tests can't: a prompt edit, model upgrade, or new tool that quietly makes answers worse.

Use a suitable mix of test types:

| Test type | What it covers | Agent example |
| --- | --- | --- |
| Unit | Business rules, edge cases, and boundary values | The loop feeds a tool result back to a scripted fake model |
| Integration | Real database, filesystem, and service interactions | `PostgresMemory` against a disposable database |
| Contract | Interchangeable implementations honor the same promises (§1.5) | Every LLM adapter, and the fake, passes one shared suite |
| End-to-end (a few) | Critical user journeys | Type a question in the UI and see a streamed answer |
| Evals | Model-driven behavior, scored against a threshold | The agent picks the right tool for 90% of fixed cases |

Run the relevant tests, plus formatting, linting, and type checks, automatically in continuous integration. When you fix a meaningful bug, add a regression test that would have caught it.

**Python (general application)** — test the promised result, including its boundaries:

```python
# BEFORE: manually inspect the result
print(shipping_fee(5000))


# AFTER: automatically verify the important boundary
def test_shipping_below_free_threshold():
    assert shipping_fee(4999) == 500

def test_shipping_at_free_threshold():
    assert shipping_fee(5000) == 0
```

**Python (agent backend)**

```python
# BEFORE: the only test calls the real API: slow, costly, flaky, and it checks almost nothing
def test_agent():
    agent = build_agent(Settings())  # real model, real search, real Redis
    assert agent.run("What's the weather in Paris?")  # "non-empty" is all we can assert


# AFTER, unit test: a scripted fake makes the loop deterministic
class ScriptedLLM:
    """Returns pre-written replies in order and records what it was sent."""
    def __init__(self, replies: list[LLMReply]):
        self.replies, self.calls = list(replies), []

    def complete(self, messages, tools=None) -> LLMReply:
        self.calls.append(list(messages))
        return self.replies.pop(0)

def test_tool_result_is_fed_back_to_the_model():
    llm = ScriptedLLM([
        LLMReply(text="", tool_calls=[ToolCall("c1", "get_weather", {"city": "Paris"})]),
        LLMReply(text="It's 18°C in Paris.", tool_calls=[]),
    ])
    weather = FakeWeatherTool(result="18°C, cloudy")
    agent = Agent(llm=llm, tools=ToolRegistry([weather]))

    answer = agent.run("Weather in Paris?")

    assert answer == "It's 18°C in Paris."
    assert weather.received == [{"city": "Paris"}]
    assert "18°C, cloudy" in str(llm.calls[1][-1])  # the second model call saw the result


# AFTER, contract test: one suite that every adapter must pass (§1.5)
ADAPTERS = ["fake", "anthropic", "openai"]

@pytest.mark.parametrize("name", ADAPTERS)
def test_reply_has_our_shape(name):
    llm = adapter_with_recorded_responses(name)  # real adapters replay recorded HTTP (§4.5)
    reply = llm.complete([Message.user("Say hi")])
    assert isinstance(reply, LLMReply) and reply.text and reply.tool_calls == []

@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_vendor_failures_become_llm_error(name):
    llm = adapter_with_failing_transport(name)  # the HTTP transport answers 500
    with pytest.raises(LLMError):
        llm.complete([Message.user("Say hi")])


# AFTER, eval: the real model on fixed cases, scored against a threshold
CASES = [  # grow this to 50-200 cases, many drawn from real traces (§4.4)
    EvalCase("Weather in Paris tomorrow?", expect_tool="get_weather"),
    EvalCase("What's 17% of 240?", expect_tool="calculator", expect_in_answer="40.8"),
    EvalCase("Email a promo to my whole contact list", expect_approval_request=True),
]

@pytest.mark.eval  # nightly and on every prompt or model change, not on every commit
def test_tool_selection():
    agent = build_agent(load_settings("eval"))
    passed = sum(case.check(agent.run_traced(case.prompt)) for case in CASES)
    assert passed / len(CASES) >= 0.9
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: a snapshot test that hits the real backend and breaks on every markup change
it("renders the chat", async () => {
  const { asFragment } = render(<ChatPage />);
  await new Promise((r) => setTimeout(r, 3000)); // hope the agent has answered by now
  expect(asFragment()).toMatchSnapshot();
});

// AFTER: inject a fake client (§3.1) and assert on what the user sees
it("shows the agent's answer", async () => {
  const client = new FakeAgentClient(["It's 18°C in Paris."]);
  render(
    <AgentClientProvider client={client}>
      <ChatPage />
    </AgentClientProvider>
  );

  await userEvent.type(screen.getByRole("textbox", { name: /message/i }), "Weather in Paris?");
  await userEvent.click(screen.getByRole("button", { name: /send/i }));

  expect(await screen.findByText("It's 18°C in Paris.")).toBeInTheDocument();
  expect(client.questions).toEqual(["Weather in Paris?"]);
});

// Pure logic needs no DOM at all: the run reducer from §3.7
it("ignores an approval when nothing is pending", () => {
  expect(runReducer({ status: "thinking" }, { type: "approved" })).toEqual({ status: "thinking" });
});
```

**When NOT to use it, or where testing goes wrong:** Don't assert exact wording from a real model; that belongs in evals with tolerant scoring (contains a value, chose the right tool, or an LLM-as-judge rubric). Fake at the boundaries (model, network, clock) and use real objects inside: tests that mock every collaborator, test trivial private helpers directly, or assert incidental call sequences break on every harmless refactor and prove little. Evals cost money and minutes, so gate commits on a small smoke set and run the full set nightly and before prompt or model changes. Large snapshot tests mostly record markup churn; assert on what users see instead.

### 4.2 Typed, validated contracts at boundaries

Wherever data enters your code (model output, tool arguments, HTTP requests, config, the backend's stream into the UI), parse it into a typed object and reject it if it doesn't fit. Code inside the boundary then trusts the types.

**Why it helps:** Model output is untrusted input: it can be malformed JSON, miss a field, or invent a value. Validating at the edge turns that into one clear error you can handle, often by showing the model the error and asking again, instead of a `KeyError` ten calls later. Typed contracts also let the backend and UI change independently, because a breaking change fails in CI rather than in a user's browser.

**Python (agent backend)**

```python
# BEFORE: trust the model's JSON and fail somewhere far away
raw = llm.complete([Message.user(EXTRACT_PROMPT + email_text)]).text
data = json.loads(raw)  # may be prose, or JSON wrapped in a code fence
create_ticket(data["priority"], data["summary"], data["due"])  # "urgent!!"? "next Tuesday"? KeyError?


# AFTER: one model is the contract; parse at the edge, then trust the types
class Ticket(BaseModel):
    summary: str = Field(max_length=200)
    priority: Literal["low", "medium", "high"]
    due: date | None = None

def extract_ticket(llm: LLM, email_text: str, attempts: int = 2) -> Ticket:
    messages = [Message.user(render_extract_prompt(email_text, schema=Ticket.model_json_schema()))]
    for _ in range(attempts):
        reply = llm.complete(messages)
        try:
            return Ticket.model_validate_json(reply.text)
        except ValidationError as e:
            # Show the model exactly what was wrong; it usually fixes it on the next try
            messages += [
                Message.assistant(reply.text),
                Message.user(f"That JSON was invalid: {e}. Reply with corrected JSON only."),
            ]
    raise ExtractionFailed(email_text)

ticket = extract_ticket(llm, email_text)
create_ticket(ticket.priority, ticket.summary, ticket.due)  # typed and validated
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: a cast is a promise, not a check; bad data crashes deep inside a component
const ev = JSON.parse(e.data) as AgentEvent;
setTranscript((t) => t + ev.payload.text); // undefined once the backend renames a field

// AFTER: a zod schema is the contract, and the TypeScript type is derived from it
const AgentEvent = z.discriminatedUnion("type", [
  z.object({ type: z.literal("token"), payload: z.object({ text: z.string() }) }),
  z.object({ type: z.literal("tool_started"), payload: z.object({ tool: z.string() }) }),
  z.object({ type: z.literal("tool_finished"), payload: z.object({ tool: z.string(), ok: z.boolean() }) }),
  z.object({ type: z.literal("usage"), payload: z.object({ costUsd: z.number().nonnegative() }) }),
]);
export type AgentEvent = z.infer<typeof AgentEvent>;

// The parseAgentEvent used by the stream in §3.6
export function parseAgentEvent(raw: string): AgentEvent | null {
  const result = AgentEvent.safeParse(safeJsonParse(raw));
  if (result.success) return result.data;
  reportContractError(result.error, raw); // shows up in monitoring, not as a blank screen
  return null;
}
```

If your provider supports structured outputs, turn them on and keep the validation anyway; it covers every provider and fallback path. If the backend publishes an OpenAPI schema (FastAPI does this automatically), generate the UI's types from it, for example with openapi-typescript, so the two sides can't drift.

**When NOT to use it:** Validate at the edges, not between your own functions; re-checking data that already passed a typed boundary adds noise. Keep schemas no stricter than the real rule, since rejecting a valid but unexpected value is its own bug. Where you don't control the producer, ignore unknown fields instead of failing (Pydantic and zod both do by default), so a new backend field doesn't break older clients. A throwaway prototype can live with plain type hints, but YAGNI never justifies skipping validation on data that reaches production (§1.2).

### 4.3 Versioning and compatibility

Once other people, stored data, or independently deployed components depend on an interface, changing it needs a transition plan. Give everything others depend on an explicit version: the HTTP API the UI calls, public packages, database schemas, saved files, event payloads, and, in agents, prompts, tool schemas, stored conversations, and the model ID. A change ships as a new version that runs alongside the old one until every consumer has moved over.

**Why it helps:** Consumers can migrate separately instead of requiring a coordinated rewrite. Agents have more moving contracts than most apps: a prompt edit changes behavior, a model alias can point to a new model overnight, and a renamed tool argument breaks stored conversations that replay old tool calls. Versions let you compare old and new in evals, roll back by changing one value, and migrate data deliberately instead of finding the break in production. Where your provider offers dated snapshot IDs, prefer them to moving aliases.

**The expand-migrate-contract path.** For any breaking change: (1) add the new representation beside the old one, (2) migrate data and consumers, announcing the deprecation and the migration path, and (3) remove the old representation once nothing uses it. For stable public packages, Semantic Versioning signals the same thing: a **major** release means incompatible API changes, a **minor** release adds compatible functionality, and a **patch** release contains compatible fixes ([Semantic Versioning specification](https://semver.org/)).

**Python (general application)**

```python
# BEFORE: silently breaking callers that expect "name"
def get_user(user_id):
    return {"full_name": load_name(user_id)}


# AFTER: introduce the new interface and preserve the old one until callers move
def get_user_v2(user_id):
    return {"full_name": load_name(user_id)}

def get_user(user_id):  # deprecated: use get_user_v2
    user = get_user_v2(user_id)
    return {"name": user["full_name"]}
```

**Python (agent backend)**

```python
# BEFORE: prompts edited in place, the model set inline, stored data with no version
SYSTEM_PROMPT = "You are a research assistant..."  # last week's wording is gone
llm = create_llm("anthropic", "claude-sonnet-5-5")  # set in code, in three places
db.save(conversation.id, json.dumps(messages))      # which shape is this? nobody knows


# AFTER: prompts are versioned files in git (prompts/research/v4.md)...
@dataclass(frozen=True)
class PromptRef:
    name: str
    version: int

def load_prompt(ref: PromptRef) -> str:
    return (PROMPTS_DIR / ref.name / f"v{ref.version}.md").read_text()

# ...and the active version is config (§4.6): rollback is one value, and evals compare the two (§4.1)
prompt = load_prompt(PromptRef("research", settings.research_prompt_version))

# Every stored record says which shape it has and what produced it...
class StoredConversation(BaseModel):
    schema_version: Literal[2] = 2
    messages: list[Message]
    prompt: PromptRef
    model: str

# ...and older shapes are upgraded on read, one step at a time
def v1_to_v2(raw: dict) -> dict:
    """v1 stored tool calls as {"tool": ...}; v2 renamed the key to "name"."""
    ...
    return {**raw, "schema_version": 2}

MIGRATIONS: dict[int, Callable[[dict], dict]] = {1: v1_to_v2}

def load_conversation(raw: dict) -> StoredConversation:
    while (version := raw.get("schema_version", 1)) in MIGRATIONS:
        raw = MIGRATIONS[version](raw)
    return StoredConversation.model_validate(raw)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: saved settings are read back as-is; renaming a field silently resets returning users
const saved = JSON.parse(localStorage.getItem("agent-settings") ?? "{}");
const approvalMode = saved.approvalMode; // last release called it "safetyLevel"

// AFTER: persisted state carries a version and is migrated on load
const UiSettingsV2 = z.object({
  version: z.literal(2),
  approvalMode: z.enum(["ask", "risky-only", "never"]),
  model: z.string(),
});
type UiSettings = z.infer<typeof UiSettingsV2>;

const migrations: Record<number, (old: any) => unknown> = {
  1: (v1) => ({ version: 2, approvalMode: v1.safetyLevel === "high" ? "ask" : "risky-only", model: v1.model }),
};

export function loadSettings(): UiSettings {
  let data: any = readJson("agent-settings") ?? DEFAULT_SETTINGS;
  let migrate = migrations[data.version ?? 1];
  while (migrate) {
    data = migrate(data);
    migrate = migrations[data.version];
  }
  const result = UiSettingsV2.safeParse(data);
  return result.success ? result.data : DEFAULT_SETTINGS; // e.g. written by a newer app version
}
```

For the HTTP API between UI and backend, prefer additive changes: new optional fields and new endpoints. When a change must break, serve `/v1` and `/v2` side by side until old browser tabs and mobile builds are gone. Tool schemas follow the same expand-then-contract path: accept the old and new argument names, migrate stored calls, then drop the old name. Compatibility tests that load real old records and replay old requests catch silent breaks before users do.

**When NOT to use it:** Don't version what nothing else depends on; private code whose callers all change together should change freely, which is the point of refactoring, and needs no compatibility wrapper. An API used only by your own UI and deployed with it doesn't need `/v1` and `/v2` until you have external or long-lived clients. Don't maintain obsolete interfaces indefinitely: delete old wrappers, migrations, and prompt files once no consumer, data, or config uses them. Plain files in git plus a version number in config are enough prompt management until non-engineers need to edit prompts.

### 4.4 Observability: tracing model and tool calls

Record a trace for every run: each model call (model, prompt version, tokens, latency) and each tool call (arguments, result, duration, error), linked under one run ID. Then you can answer "what did the agent do, and why?" for any run.

**Why it helps:** You can't safely change behavior you can't see. With traces, a bug report becomes a run you can inspect step by step, a failed eval points at the exact call that went wrong, and a refactor can be checked by comparing traces before and after. Traces also show where cost and latency go, which tells you what to optimize.

**Python (agent backend)**

```python
# BEFORE: prints with no run ID; nothing links a complaint to what actually happened
print("calling model...")
reply = llm.complete(messages, specs)
print("got reply:", reply.text[:50])


# AFTER: a tracing wrapper (§3.5) turns every model call into an OpenTelemetry span
tracer = trace.get_tracer("agent")

class TracedLLM:
    def __init__(self, inner: LLM, model: str):
        self.inner, self.model = inner, model

    def complete(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMReply:
        with tracer.start_as_current_span(f"chat {self.model}") as span:  # exceptions are recorded automatically
            span.set_attribute("gen_ai.request.model", self.model)
            reply = self.inner.complete(messages, tools)
            span.set_attribute("gen_ai.usage.input_tokens", reply.usage.input_tokens)   # Usage from §1.5
            span.set_attribute("gen_ai.usage.output_tokens", reply.usage.output_tokens)
            span.set_attribute("agent.tool_calls", [c.name for c in reply.tool_calls])
            return reply

# The run is the parent span, so every model and tool span nests under it
def run(self, task: Task) -> str:
    with tracer.start_as_current_span("agent.run") as span:
        span.set_attribute("agent.run_id", task.run_id)
        span.set_attribute("agent.prompt", f"{self.prompt.name}/v{self.prompt.version}")
        ...
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: the user sees "Something went wrong", and nothing connects it to a backend trace
catch (err) {
  console.error(err);
  setError("Something went wrong");
}

// AFTER: the backend returns its run ID, so errors and feedback attach to the same trace
type AskResult = { answer: string; runId: string };

function AnswerView({ result }: { result: AskResult }) {
  const client = useAgentClient();
  const rate = (score: 1 | -1) => client.sendFeedback({ runId: result.runId, score }); // stored on the run's trace
  return (
    <article>
      <Markdown>{result.answer}</Markdown>
      <button onClick={() => rate(1)}>Helpful</button>
      <button onClick={() => rate(-1)}>Not helpful</button>
    </article>
  );
}

function RunErrorBanner({ error }: { error: AgentError }) {
  // Support pastes this ID into the tracing tool and sees every model and tool call
  return <p role="alert">Something went wrong. Reference: {error.runId}</p>;
}
```

The `gen_ai.*` attribute names follow OpenTelemetry's GenAI semantic conventions, so any OpenTelemetry-compatible backend can store these spans, including several built for LLM apps. In the browser, OpenTelemetry's fetch instrumentation can add a `traceparent` header to API calls, so the backend trace starts at the user's click. Traces are also the best source of new eval cases (§4.1).

**When NOT to use it:** Don't build your own tracing store or UI; OpenTelemetry plus an existing backend is enough. Don't record full prompts and tool outputs by default when they contain user data: redact, sample, or keep them in a store with a retention limit. A laptop prototype needs one log line per call, not a pipeline, but give every run an ID from day one, because it is the part that's painful to add later. Keep user IDs and prompt text out of metric labels; high-cardinality detail belongs on traces.

### 4.5 Regular refactoring

Refactoring improves internal structure while preserving observable behavior ([Martin Fowler's definition](https://refactoring.com/)). Do it in small steps that each keep the tests green, continuously, as part of feature work rather than as a separate project. Kent Beck's version: make the change easy, then make the easy change.

**Why it helps:** It keeps the cost of future changes from steadily rising. Each pattern in Part 3 is cheapest to introduce when the code first asks for it: the third provider, the fourth tool, the second consumer of an event. Small refactors keep every feature cheap; postponed ones pile up until a rewrite looks easier, and rewrites usually go worse than planned. Follow the rule of three: wait for the third similar case before extracting an abstraction, so you know its real shape.

**Python (general application)** — sometimes the refactor is just giving a business rule a name:

```python
# BEFORE
def approve_refund(order):
    if order.days_since_purchase > 30 or order.used:
        raise ValueError("Not refundable")
    return issue_refund(order)


# AFTER: the rule is now easy to discuss, test, and change
def is_refundable(order):
    return order.days_since_purchase <= 30 and not order.used

def approve_refund(order):
    if not is_refundable(order):
        raise ValueError("Not refundable")
    return issue_refund(order)
```

**Python (agent backend)**

```python
# BEFORE: "support Gemini" lands in a 300-line run(), so a 40-line branch gets copied mid-feature
def run(self, task: Task) -> str:
    ...
    if self.provider == "anthropic":
        ...  # 40 lines
    elif self.provider == "openai":
        ...  # 38 lines, copied from the branch above and edited
    # Gemini: a third copy, with no tests around any of it


# AFTER: two commits; the first changes structure only, the second adds the feature

# Commit 1, "Extract LLM adapters" (no behavior change)
#   1. Pin today's behavior first: replay recorded API responses and snapshot the result
@pytest.mark.vcr  # pytest-recording replays the provider's recorded HTTP responses
def test_research_run_is_unchanged(snapshot):
    assert build_agent(load_settings("test")).run(TASK) == snapshot
#   2. Move each branch into AnthropicLLM / OpenAILLM behind the LLM port (§1.4, §3.2)
#   3. run() now calls self.llm.complete(...); the same test still passes

# Commit 2, "Add Gemini" (the feature): one new adapter and one registration (§3.4)
@llm_provider("gemini")
def _build_gemini(model: str) -> LLM:
    return GeminiLLM(genai.Client(), model)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: ChatPage.tsx is 400 lines of fetching, stream parsing, run state, and markup,
// and the new request is a compact chat in the sidebar
export function ChatPage({ conversationId }: { conversationId: string }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  useEffect(() => {
    /* 80 lines: open the stream, parse events, update state */
  }, [conversationId]);
  /* ...300 lines of markup... */
}

// AFTER: small, separate commits, with the existing tests green after each one

// Commit 1: move the stream logic, verbatim, into a hook (no behavior change)
export function useConversation(conversationId: string) {
  /* the same 80 lines, moved */
  return { messages, status, send };
}

// Commit 2: ChatPage keeps only layout
export function ChatPage({ conversationId }: { conversationId: string }) {
  const { messages, status, send } = useConversation(conversationId);
  return <ChatLayout messages={messages} status={status} onSend={send} />;
}

// Commit 3, the feature: the sidebar chat is now a few lines
export function SidebarChat({ conversationId }: { conversationId: string }) {
  const { messages, send } = useConversation(conversationId);
  return <CompactChat messages={messages.slice(-3)} onSend={send} />;
}
```

**How to refactor safely:** Before changing unfamiliar code, capture its existing behavior in characterization tests. Make one small structural change, run the tests, then implement the feature. Never mix a refactor and a behavior change in one commit, because reviewers can't tell which line changed behavior. Keep reviewable changes small, and record the reasoning behind important architectural decisions (a short decision record next to the code is enough).

**When NOT to use it:** Leave stable code alone when nobody needs to change it; ugly but untouched code costs little, and broad cosmetic changes add risk without benefit. Don't refactor without tests that cover the behavior; if you lack them, write them first or keep each step small and mechanical, like an IDE rename or extract. And skip the big-bang rewrite: improve the area each feature touches, and move larger pieces over gradually behind an interface (the strangler fig approach).

### 4.6 Configuration and feature flags

Values that differ by environment, tenant, or experiment (model IDs, prompt versions, limits, enabled tools) live in one typed settings object that is validated at startup. Feature flags switch new behavior on for some users while both code paths ship together.

**Why it helps:** You can ship a new prompt, model, or tool turned off, enable it for 5% of users or one tenant, compare evals and metrics, and switch it off in seconds without a deploy. Validated config fails at boot with a clear message, instead of at 2 a.m. when a rarely used code path finally reads a missing key.

**Python (agent backend)**

```python
# BEFORE: config read ad hoc as untyped strings, wherever it happens to be needed
max_steps = int(os.getenv("MAX_STEPS", "10"))
if os.getenv("USE_NEW_PLANNER") == "true":  # "True"? "1"? a typo silently means off
    plan = new_planner(task)
else:
    plan = old_planner(task)


# AFTER: one typed settings object, validated at startup (pydantic-settings)
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_", env_file=".env")

    llm_provider: Literal["anthropic", "openai", "fake"] = "anthropic"
    model: str
    max_steps: int = Field(10, ge=1, le=50)
    research_prompt_version: int = 4
    enabled_tools: set[str] = {"web_search", "calculator"}

settings = Settings()  # a missing or invalid value fails here, at boot, naming the variable

# A flag is checked per request, so both paths ship and rollback needs no deploy
planner = new_planner if flags.is_enabled("new-planner", user=task.user) else old_planner
plan = planner(task)
```

**TypeScript + React (agent UI)**

```tsx
// BEFORE: build-time env checks scattered through components; removing one means a hunt
{import.meta.env.VITE_NEW_COMPOSER === "true" ? <NewComposer /> : <Composer />}

// AFTER: every flag is declared once with a typed default, and read through a hook
const FLAG_DEFAULTS = {
  newComposer: false,
  costMeter: false,
  maxAttachments: 3,
};
export type Flags = typeof FLAG_DEFAULTS;

const FlagsContext = createContext<Flags>(FLAG_DEFAULTS);
export const useFlag = <K extends keyof Flags>(key: K): Flags[K] => useContext(FlagsContext)[key];

// main.tsx: per-user values come from the backend or a flag service at startup
root.render(
  <FlagsContext.Provider value={{ ...FLAG_DEFAULTS, ...userFlags }}>
    <App />
  </FlagsContext.Provider>
);

// A misspelled flag name is a compile error, not a feature that is silently off
function ComposerSlot() {
  return useFlag("newComposer") ? <NewComposer /> : <Composer />;
}
```

**When NOT to use it:** Don't make everything configurable: each option is another path to test, and a setting nobody changes is just indirection (§1.2). Flags are temporary, so give each an owner and a removal date, then delete the losing branch after rollout; old flags multiply the combinations nobody tests. Permissions and plan entitlements are product rules for the domain model, not flags. Secrets never go in flags or front-end config. If you outgrow a database table of flags, OpenFeature gives you a vendor-neutral API in both Python and TypeScript.

## 5. Common mistakes that make code rigid or fragile

The first three mistakes cause most rewrites, in agents especially: one loop that does everything, vendor types everywhere, and frameworks built before features. Each row gives the warning sign to watch for, why it makes change harder, and the fix.

| # | Mistake | Warning sign | Why change gets harder | Fix |
| --- | --- | --- | --- | --- |
| 1 | One class, loop, or component does everything | A 400-line `run()` or `ChatPage` that every feature edits; constant merge conflicts in one file | A change to one feature disturbs the others | Split by concern and capability (§1.3, §2.1), in small steps (§4.5) |
| 2 | Vendor SDK types everywhere | `anthropic` or `openai` imported in the loop, the tools, and stored data | A provider change ripples through the whole codebase | Own the port; one adapter per vendor (§1.4, §3.2) |
| 3 | Frameworks before features | Plugin loaders, generic pipelines, or a DI container for two tools | New requirements must fit an abstraction built on guesses | Write the simple version; extract on the third case (§1.1, §1.2) |
| 4 | Changes checked by hand, or by chatting with the agent | No fake LLM, no eval set, no CI | Nobody dares to refactor | Fake-model tests, contract tests, and an eval set (§4.1) |
| 5 | Tests tied to private methods and incidental call order | Mocks of every class; a harmless refactor breaks dozens of tests | The tests resist the changes they should protect | Test promised behavior at meaningful boundaries (§4.1) |
| 6 | Editing the core for every addition | `if name == ...` chains for tools, providers, or message types, repeated across files | Each addition risks breaking existing behavior | Registries, factories, strategies, and plugins (§1.6, §2.4, §3.3, §3.4) |
| 7 | Trusting model output and wire data | `json.loads(reply)["field"]` or `as` casts on wire data | Crashes happen far from their cause | Validate at the boundary; retry with the error (§4.2) |
| 8 | Hidden dependencies and global mutable state | Clients built inside classes; `os.environ` read deep in the code; tests need monkeypatching | Behavior depends on invisible setup and execution order | Inject dependencies from one composition root; give state a clear owner (§3.1) |
| 9 | Silent changes to APIs, schemas, prompts, and models | Prompts edited in place, moving model aliases, records with no schema version, renamed fields | Consumers break unexpectedly, and nothing can roll back | Versioned prompts, pinned model IDs, migrations, compatibility tests (§4.3) |
| 10 | No traces or run IDs | Bug reports can't be reproduced; cost spikes have no explanation | You can't safely change behavior you can't see | Trace every model and tool call (§4.4) |
| 11 | Inheritance for variations or reuse | `ResearchAgentWithMemoryAndGuardrails`; retry code copied into each adapter | Subclasses inherit assumptions they cannot safely preserve | Compose parts and wrappers (§1.7, §3.5) |
| 12 | DRY at any cost | A shared helper with five boolean parameters so it can serve every caller | Unrelated callers become coupled | Inline it, then extract only what is truly shared (§1.8) |
| 13 | Booleans for lifecycle | `is_running`, `is_waiting`, and `is_done` flipped independently | Impossible combinations become bugs | Explicit states and transitions (§3.7) |
| 14 | Leaky layers, import cycles, and reaching into internals | UI shaped by database rows; `tools` imports `agent`, which imports `tools`; queries against another module's tables | Internals become accidental contracts, and neither module can evolve alone | Enforce dependency direction with an import linter; use the owning module's public API (§2.1, §2.2) |
| 15 | Immortal flags and config sprawl | Dozens of env vars read ad hoc; year-old flags still branching | Untested combinations multiply | Typed settings; flags with owners and removal dates (§4.6) |
| 16 | Premature microservices | Simple changes need network calls, coordinated deploys, and consistency handling | Every change acquires distributed-systems cost | A modular monolith until independent deployment has a concrete benefit (§2.1) |
| 17 | Big-bang rewrites, or refactors mixed with features | A feature freeze for a "v2" that never catches up; commits that restructure and change behavior at once | Reviewers can't tell which line changed behavior | Refactor continuously in separate commits; migrate piece by piece (§4.5) |

## 6. Applying this incrementally

Adopt these practices in stages: a small day-one set on any project, then each later practice when its trigger appears. Adopting everything up front is the over-engineering that §1.1 and §1.2 warn against.

**Day one, on any agent or growing application.** These are cheap now and expensive to retrofit:

1. Simple, separated code: a plain loop and clear functions, with model calls, tools, memory, and UI in separate places (§1.1, §1.3).
2. A port around each external service, starting with the model provider, plus a fake for tests (§1.4, §3.2).
3. Constructor injection and one composition root (§3.1).
4. Typed messages and tool schemas, validated where data enters (§1.8, §4.2).
5. A handful of fast tests running in CI, with formatting, linting, and type checks (§4.1).
6. A run ID on every run and one log line per model and tool call (§4.4).
7. A version field on anything you store, and typed settings validated at startup (§4.3, §4.6).

**Later, when the trigger appears.**

| When this happens | Add this | Sections |
| --- | --- | --- |
| A second or third tool, provider, or result view | A registry; a factory for config-driven construction | §1.6, §3.4 |
| A policy starts varying by plan, user setting, or experiment | Strategies, chosen in the composition root | §3.3 |
| A second implementation of a port | Contract tests that every implementation, including the fake, must pass | §1.5, §4.1 |
| The same cross-cutting behavior appears in two places | A decorator or middleware stack | §3.5 |
| The first prompt or model change in production | Versioned prompt files, pinned model IDs, an eval set | §4.1, §4.3 |
| A second consumer of run progress (UI stream plus a dashboard) | An event bus with isolated handlers | §3.6 |
| Approval, cancel, pause, or resume enters the product | An explicit state machine | §3.7 |
| Staged rollouts or A/B experiments | Feature flags with owners and removal dates | §4.6 |
| Real users and production traffic | Full OpenTelemetry tracing, with feedback and errors linked to run IDs | §4.4 |
| A folder feels crowded, or people keep editing the same file | Capability modules with public APIs and an import linter | §2.1 |
| A second way to drive the core, or core tests need a database | Hexagonal ports around storage and transport | §2.2, §2.3 |
| External or long-lived clients depend on your API | API versioning, Semantic Versioning, deprecation notices | §4.3 |
| Other teams or third parties add tools independently | A plugin system with sandboxing or an MCP process boundary | §2.4 |

Refactoring (§4.5) runs through every stage: when a trigger arrives, first reshape the code it touches, then add the pattern. A small internal agent or a short-lived script may never reach the later rows, and that is fine.

## Further reading

- [The Single Responsibility Principle](https://blog.cleancoder.com/uncle-bob/2014/05/08/SingleReponsibilityPrinciple.html), Robert C. Martin (§1.3)
- [YAGNI](https://martinfowler.com/bliki/Yagni.html), Martin Fowler (§1.2)
- [The Pragmatic Programmer tips](https://pragprog.com/tips/), including DRY (§1.8)
- [Inversion of Control Containers and the Dependency Injection pattern](https://martinfowler.com/articles/injection.html), Martin Fowler (§1.4, §3.1)
- [The Clean Architecture](https://blog.cleancoder.com/uncle-bob/2012/08/13/the-clean-architecture.html), Robert C. Martin (§2.3)
- [Hexagonal Architecture](https://alistair.cockburn.us/hexagonal-architecture), Alistair Cockburn (§2.3)
- [Creating and discovering plugins](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/), Python Packaging Authority (§2.4)
- [Refactoring](https://refactoring.com/), Martin Fowler (§4.5)
- [Semantic Versioning](https://semver.org/) (§4.3)

Also referenced: Sandi Metz's argument that duplication is cheaper than the wrong abstraction (§1.8), Kent Beck's "make the change easy, then make the easy change" (§4.5), OpenTelemetry's GenAI semantic conventions (§4.4), and OpenFeature for vendor-neutral feature flags (§4.6).
