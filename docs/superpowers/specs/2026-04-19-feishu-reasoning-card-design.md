# Feishu Reasoning Card Design

## Goal

Extend the long-connection Feishu gateway so each reply card can stream three kinds of information in one message reply:

1. The main answer body
2. A collapsed-by-default `reasoning` section that streams Codex-exposed reasoning text and tool activity for the current turn
3. A smaller footer that continues to show runtime metadata

After the functional changes are complete and validated, package the long-connection runtime as a user-level macOS `launchd` service.

## Scope

In scope:

- Replace the current flat streaming text model with a structured event model
- Render reply cards with body, collapsible reasoning section, and footer
- Stream reasoning and tool activity during generation
- Keep replies anchored to the user's original message in p2p chat
- Reduce footer visual weight
- Add `launchd` artifacts and documentation after feature completion

Out of scope:

- Exposing private or non-emitted chain-of-thought
- Querying Codex quota or desktop-only usage endpoints
- Group-specific UX changes beyond existing mention and reply behavior

## User Experience

### Reply behavior

- The gateway reacts to the incoming message immediately
- The gateway replies to the incoming message with a single interactive card
- The card updates in place throughout the turn
- The card does not create a separate topic in p2p chats

### Card structure

The card will contain three sections:

1. `Answer`
   - Streams the assistant answer as it is produced
2. `reasoning`
   - Collapsed by default
   - Expands inline within the same card
   - Streams turn-local reasoning text and tool activity
3. `Footer`
   - Two-line runtime metadata block
   - Smaller and lighter than the answer body

### Reasoning section contents

The expanded `reasoning` section contains:

- `Reasoning`
  - Text emitted by Codex events whose type is explicitly `reasoning`
- `Tools`
  - Tool call records captured from the same turn
  - Normal case: tool name, status, concise input summary, concise output summary
  - Failure case: include fuller arguments and error details to help debugging

The reasoning section is limited to the current user message only. Earlier turns are not replayed into the card.

## Technical Approach

### Recommended architecture

Use patch-based streaming as the primary card update strategy.

Rationale:

- The current CardKit flow assumes a simple `content` element plus a `note` element
- The new UI needs a multi-section card with collapsible content and synchronized updates
- Patch-based updates allow the whole card body to be regenerated from one canonical in-memory state on each update

The existing CardKit implementation may remain in the codebase temporarily if needed for fallback, but the reasoning-card path should use patch-based card updates as the primary mechanism.

### Structured stream model

The current stream parser flattens `agent_message` and `reasoning` into one text field. This needs to be replaced with a structured turn state.

Add a turn-state model with at least:

- `answer_text`
- `reasoning_text`
- `tool_events`
- `usage`
- `thread_id`

Tool events should track:

- stable item id if present
- tool name
- lifecycle status: started, updated, completed, failed
- summarized input
- summarized output
- error text when available

The stream parser should update this state incrementally as JSON events arrive and emit snapshots to the bridge.

### Card rendering model

Introduce a card renderer that builds card JSON from structured turn state instead of raw markdown text alone.

The renderer should:

- produce the main answer section
- produce the collapsible `reasoning` section
- produce a small footer section
- gracefully handle empty reasoning or empty tool lists during early streaming

The collapsible section title should be exactly `reasoning`.

Expanded content labels should be:

- `Reasoning`
- `Tools`

### Footer styling

The footer should remain text-based but be visually de-emphasized.

Implementation target:

- keep grey coloring
- use the smallest supported practical text styling within Feishu card constraints
- if exact font sizing is not consistently supported by Feishu markdown rendering, prefer a stable fallback that still makes the footer visibly lighter than the answer body

### Launchd packaging

After functional completion:

- add a user-level `LaunchAgent` plist
- run the long-connection entrypoint
- load environment from the project `.env` or a documented env file path
- write stdout/stderr logs to deterministic local files
- document install, unload, restart, and log inspection steps

This should be user-scoped, not system-scoped.

## Data Flow

1. Feishu long connection receives a message event
2. Bridge validates and deduplicates the event
3. Bridge reacts to the incoming message
4. Bridge creates a placeholder reply card targeting the original message
5. Codex stream starts or resumes the mapped session
6. Stream events update in-memory turn state:
   - answer text
   - reasoning text
   - tool records
   - usage
   - resulting thread id
7. Bridge throttles updates and patches the full card from the latest turn state
8. On completion or failure, bridge renders final footer and final reasoning/tool state
9. Thread mapping persists for subsequent turns in the same p2p session

## Error Handling

- If reasoning events are absent, the `reasoning` section still renders and shows a minimal empty-state message
- If tool events are missing or partial, the answer stream must continue unaffected
- If a stream update fails, the bridge logs the failure and retries on the next throttled update opportunity
- If the final card close fails, the bridge logs the error without re-running Codex
- If resume fails because the Codex session is stale, the bridge clears the mapping and starts a new session, preserving existing behavior

## Testing

Add or update tests for:

- stream parser separates answer text from reasoning text
- stream parser captures tool lifecycle records
- card renderer includes a collapsed `reasoning` section
- card renderer streams reasoning/tool content as state changes
- footer rendering remains two-line and visually de-emphasized
- p2p replies remain direct replies to the original message
- failure tool events expose richer error detail than successful tool events

Verification should include:

- unit tests
- syntax validation
- one manual Feishu long-connection test after restart

## Risks And Mitigations

### Feishu card capability mismatch

Risk:

- Some desired layout or font styling may not be uniformly supported across card patch updates

Mitigation:

- prefer the simplest supported card schema
- keep the reasoning renderer text-first
- fall back to stable visual de-emphasis rather than exact typography fidelity

### Event shape variability from Codex

Risk:

- Tool events may vary by item type or field names

Mitigation:

- parse conservatively
- store unknown fields only when needed for failure display
- cover expected variants with tests based on observed event shapes

### Card update volume

Risk:

- Full-card patch updates may be heavier than single-element updates

Mitigation:

- reuse the existing throttle interval
- only patch when structured state materially changes
- summarize tool output aggressively in the success path

## Implementation Order

1. Refactor stream parsing into structured turn snapshots
2. Build card renderer for answer, reasoning, and footer
3. Switch reasoning-card flow to patch-based streaming
4. Add tests for parser and card rendering
5. Validate manually in Feishu
6. Add `launchd` packaging and docs

## Success Criteria

- A single p2p reply card streams the answer body in place
- The same card contains a collapsed-by-default `reasoning` section
- Expanding the section shows current-turn reasoning text and tool activity
- Reasoning and tool activity update while the answer is still streaming
- Footer is visibly lighter and smaller than the main answer body
- The service can later be started reliably as a user-level `launchd` agent
