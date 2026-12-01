import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DurinClient } from "@/lib/durin-client";
import * as api from "@/lib/api";
import type { MemoryPins } from "@/lib/api";
import { ClientProvider } from "@/providers/ClientProvider";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchMemoryGraph: vi.fn(),
  fetchMemorySubgraph: vi.fn(),
  fetchMemoryEntity: vi.fn(),
  fetchMemoryPins: vi.fn(),
  setMemoryPin: vi.fn(),
}));

import { MemoryGraphView } from "@/components/MemoryGraphView";

function wrap(children: ReactNode) {
  return (
    <ClientProvider client={{} as unknown as DurinClient} token="tok">
      {children}
    </ClientProvider>
  );
}

const STATS = {
  node_count: 3,
  edge_count: 0,
  phantom_count: 0,
  truncated_nodes: false,
  truncated_edges: false,
  types: ["feedback", "practice", "person"],
};

const GRAPH = {
  nodes: [
    { id: "feedback:reply-language", type: "feedback", name: "Reply language", aliases: [], weight: 4 },
    { id: "practice:small-commits", type: "practice", name: "Small commits", aliases: [], weight: 2 },
    { id: "person:aurora", type: "person", name: "Aurora", aliases: [], weight: 5 },
  ],
  edges: [],
  stats: STATS,
};

type Pin = NonNullable<api.MemoryEntityDetail["pin"]>;

function entityDetail(ref: string, pin?: Pin): api.MemoryEntityDetail {
  const [type, slug] = ref.split(":");
  return {
    ref,
    page: {
      type,
      name: slug,
      aliases: [],
      identifiers: null,
      extra: {},
      body: "A page.",
      dream_processed_through: null,
    },
    ...(pin ? { pin } : {}),
    provenance: [],
    history: [],
    archive: [],
    entries: [],
  };
}

const NO_PINS: MemoryPins = {
  budget: 1500,
  tokens: 0,
  person_tokens: 0,
  over_budget: false,
  pins: [],
};

const REPLY_PERSON = {
  ref: "feedback:reply-language",
  name: "Reply language",
  type: "feedback",
  tokens: 93,
  owner: "person" as const,
};
const COMMITS_AUTO = {
  ref: "practice:small-commits",
  name: "Small commits",
  type: "practice",
  tokens: 1388,
  owner: "auto" as const,
};

const TWO_PINS: MemoryPins = {
  budget: 1500,
  tokens: 1481,
  person_tokens: 93,
  over_budget: false,
  pins: [REPLY_PERSON, COMMITS_AUTO],
};

/** Render the memory page and open one entity's detail panel. */
async function openEntity(name: string) {
  const user = userEvent.setup();
  render(wrap(<MemoryGraphView active />));
  await user.click(await screen.findByText(name));
  return user;
}

const pinGroup = () => screen.findByRole("group", { name: "Pinned rules" });

describe("entity panel pin controls", () => {
  const nativeDialogs = {
    alert: vi.fn(),
    confirm: vi.fn(),
    prompt: vi.fn(),
  };

  beforeEach(() => {
    localStorage.clear();
    vi.mocked(api.fetchMemoryGraph).mockReset().mockResolvedValue(GRAPH);
    vi.mocked(api.fetchMemorySubgraph).mockReset().mockResolvedValue({ ...GRAPH, nodes: [] });
    vi.mocked(api.fetchMemoryEntity).mockReset().mockResolvedValue(null);
    vi.mocked(api.fetchMemoryPins).mockReset().mockResolvedValue(NO_PINS);
    vi.mocked(api.setMemoryPin).mockReset();
    for (const fn of Object.values(nativeDialogs)) fn.mockReset();
    vi.stubGlobal("alert", nativeDialogs.alert);
    vi.stubGlobal("confirm", nativeDialogs.confirm);
    vi.stubGlobal("prompt", nativeDialogs.prompt);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("pins an unpinned rule and says when the change applies", async () => {
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("feedback:reply-language", {
        eligible: true,
        pinned: false,
        owner: null,
        tokens: 93,
      }),
    );
    vi.mocked(api.setMemoryPin).mockResolvedValue({
      ...NO_PINS,
      tokens: 93,
      person_tokens: 93,
      pins: [REPLY_PERSON],
    });
    const user = await openEntity("Reply language");

    const group = await pinGroup();
    expect(within(group).getByText("Not pinned")).toBeInTheDocument();
    expect(within(group).getByText("93 tokens")).toBeInTheDocument();
    expect(within(group).queryByRole("button", { name: "Unpin" })).toBeNull();
    expect(within(group).queryByText("Applies from the next conversation.")).toBeNull();

    await user.click(within(group).getByRole("button", { name: "Pin" }));

    expect(api.setMemoryPin).toHaveBeenCalledWith("tok", "feedback:reply-language", true);
    expect(await within(group).findByText("Pinned by you")).toBeInTheDocument();
    expect(within(group).getByText("Applies from the next conversation.")).toBeInTheDocument();
    expect(within(group).getByRole("button", { name: "Unpin" })).toBeInTheDocument();
    expect(within(group).queryByRole("button", { name: "Pin" })).toBeNull();
    // The toolbar count follows the change without a second fetch.
    expect(screen.getByRole("button", { name: /Pinned rules/ })).toHaveTextContent("1");
  });

  it("offers Unpin and Keep pinned for an automatically pinned rule", async () => {
    vi.mocked(api.fetchMemoryPins).mockResolvedValue(TWO_PINS);
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("practice:small-commits", {
        eligible: true,
        pinned: true,
        owner: "auto",
        tokens: 1388,
      }),
    );
    vi.mocked(api.setMemoryPin).mockResolvedValue({
      ...TWO_PINS,
      person_tokens: 1481,
      pins: [REPLY_PERSON, { ...COMMITS_AUTO, owner: "person" }],
    });
    const user = await openEntity("Small commits");

    const group = await pinGroup();
    expect(within(group).getByText("Pinned automatically")).toBeInTheDocument();
    expect(within(group).getByText("1,388 tokens")).toBeInTheDocument();
    expect(within(group).getByRole("button", { name: "Unpin" })).toBeInTheDocument();

    await user.click(within(group).getByRole("button", { name: "Keep pinned" }));

    expect(api.setMemoryPin).toHaveBeenCalledWith("tok", "practice:small-commits", true);
    expect(await within(group).findByText("Pinned by you")).toBeInTheDocument();
    expect(within(group).queryByRole("button", { name: "Keep pinned" })).toBeNull();
  });

  it("unpins a pinned rule", async () => {
    vi.mocked(api.fetchMemoryPins).mockResolvedValue(TWO_PINS);
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("feedback:reply-language", {
        eligible: true,
        pinned: true,
        owner: "person",
        tokens: 93,
      }),
    );
    vi.mocked(api.setMemoryPin).mockResolvedValue({
      ...TWO_PINS,
      tokens: 1388,
      person_tokens: 0,
      pins: [COMMITS_AUTO],
    });
    const user = await openEntity("Reply language");

    const group = await pinGroup();
    expect(within(group).getByText("Pinned by you")).toBeInTheDocument();
    await user.click(within(group).getByRole("button", { name: "Unpin" }));

    expect(api.setMemoryPin).toHaveBeenCalledWith("tok", "feedback:reply-language", false);
    expect(await within(group).findByText("Not pinned")).toBeInTheDocument();
    expect(within(group).getByRole("button", { name: "Pin" })).toBeInTheDocument();
  });

  it("disables the buttons while the change is in flight", async () => {
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("feedback:reply-language", {
        eligible: true,
        pinned: false,
        owner: null,
        tokens: 93,
      }),
    );
    let resolve: (v: MemoryPins) => void = () => {};
    vi.mocked(api.setMemoryPin).mockReturnValue(
      new Promise((r) => {
        resolve = r;
      }),
    );
    const user = await openEntity("Reply language");

    const group = await pinGroup();
    const button = within(group).getByRole("button", { name: "Pin" });
    await user.click(button);
    expect(button).toBeDisabled();
    await user.click(button);
    expect(api.setMemoryPin).toHaveBeenCalledTimes(1);

    resolve({ ...NO_PINS, tokens: 93, person_tokens: 93, pins: [REPLY_PERSON] });
    await waitFor(() =>
      expect(within(group).getByRole("button", { name: "Unpin" })).toBeEnabled(),
    );
  });

  it.each([
    ["a page that is not guidance", { eligible: false, pinned: false, owner: null, tokens: 12 } as Pin],
    ["a detail without pin state", undefined],
  ])("shows no pin controls for %s", async (_label, pin) => {
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(entityDetail("person:aurora", pin));
    await openEntity("Aurora");

    // The panel finished loading: its body is on screen.
    expect(await screen.findByText("A page.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Pinned rules" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Pin" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Unpin" })).toBeNull();
  });

  it("explains inline, with the numbers, when the rule does not fit", async () => {
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("practice:small-commits", {
        eligible: true,
        pinned: false,
        owner: null,
        tokens: 1388,
      }),
    );
    vi.mocked(api.setMemoryPin).mockRejectedValue(
      new api.ApiError(409, "HTTP 409", "would not fit", {
        tokens: 1388,
        person_tokens: 1200,
        budget: 1500,
      }),
    );
    const user = await openEntity("Small commits");

    const group = await pinGroup();
    await user.click(within(group).getByRole("button", { name: "Pin" }));

    const alert = await within(group).findByRole("alert");
    expect(alert).toHaveTextContent(
      "It does not fit: this rule costs 1,388 tokens and the rules you pinned already use 1,200 of 1,500. Unpin another rule first.",
    );
    // Still unpinned, no success note, and nothing went through a native dialog.
    expect(within(group).getByText("Not pinned")).toBeInTheDocument();
    expect(within(group).getByRole("button", { name: "Pin" })).toBeEnabled();
    expect(within(group).queryByText("Applies from the next conversation.")).toBeNull();
    for (const fn of Object.values(nativeDialogs)) expect(fn).not.toHaveBeenCalled();
  });

  it("shows other failures inline", async () => {
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("feedback:reply-language", {
        eligible: true,
        pinned: false,
        owner: null,
        tokens: 93,
      }),
    );
    vi.mocked(api.setMemoryPin).mockRejectedValue(
      new api.ApiError(404, "HTTP 404", "entity not found: feedback:reply-language"),
    );
    const user = await openEntity("Reply language");

    const group = await pinGroup();
    await user.click(within(group).getByRole("button", { name: "Pin" }));

    expect(await within(group).findByRole("alert")).toHaveTextContent(
      "entity not found: feedback:reply-language",
    );
  });
});

describe("pinned rules overview", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(api.fetchMemoryGraph).mockReset().mockResolvedValue(GRAPH);
    vi.mocked(api.fetchMemorySubgraph).mockReset().mockResolvedValue({ ...GRAPH, nodes: [] });
    vi.mocked(api.fetchMemoryEntity).mockReset().mockResolvedValue(null);
    vi.mocked(api.fetchMemoryPins).mockReset().mockResolvedValue(TWO_PINS);
    vi.mocked(api.setMemoryPin).mockReset();
  });

  async function openOverview() {
    const user = userEvent.setup();
    render(wrap(<MemoryGraphView active />));
    const trigger = await screen.findByRole("button", { name: /Pinned rules/ });
    await waitFor(() => expect(trigger).toHaveTextContent("2"));
    await user.click(trigger);
    return { user, panel: await screen.findByRole("region", { name: "Pinned rules" }) };
  }

  it("lists every pin with its owner, cost and the budget in use", async () => {
    const { panel } = await openOverview();

    expect(within(panel).getByText("1,481 / 1,500 tokens")).toBeInTheDocument();
    expect(within(panel).queryByRole("alert")).toBeNull();

    const rows = within(panel).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Reply language");
    expect(rows[0]).toHaveTextContent("feedback");
    expect(rows[0]).toHaveTextContent("93 tokens");
    expect(within(rows[0]).getByText("You")).toBeInTheDocument();
    expect(rows[1]).toHaveTextContent("Small commits");
    expect(rows[1]).toHaveTextContent("1,388 tokens");
    expect(within(rows[1]).getByText("Automatic")).toBeInTheDocument();
  });

  it("unpins from a row and shows the refreshed list", async () => {
    vi.mocked(api.setMemoryPin).mockResolvedValue({
      ...TWO_PINS,
      tokens: 93,
      pins: [REPLY_PERSON],
    });
    const { user, panel } = await openOverview();

    await user.click(within(panel).getByRole("button", { name: "Unpin Small commits" }));

    expect(api.setMemoryPin).toHaveBeenCalledWith("tok", "practice:small-commits", false);
    await waitFor(() => expect(within(panel).getAllByRole("listitem")).toHaveLength(1));
    expect(within(panel).queryByText("Small commits")).toBeNull();
    expect(within(panel).getByText("93 / 1,500 tokens")).toBeInTheDocument();
    expect(within(panel).getByText("Applies from the next conversation.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Pinned rules/ })).toHaveTextContent("1");
  });

  it("opens a rule's page from its name", async () => {
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("practice:small-commits", {
        eligible: true,
        pinned: true,
        owner: "auto",
        tokens: 1388,
      }),
    );
    const { user, panel } = await openOverview();

    await user.click(within(panel).getByRole("button", { name: "Small commits" }));

    await waitFor(() =>
      expect(api.fetchMemoryEntity).toHaveBeenCalledWith("tok", "practice:small-commits"),
    );
    const group = await screen.findByRole("group", { name: "Pinned rules" });
    expect(within(group).getByText("Pinned automatically")).toBeInTheDocument();
  });

  it("follows a pin made from the entity panel", async () => {
    vi.mocked(api.fetchMemoryPins).mockResolvedValue(NO_PINS);
    vi.mocked(api.fetchMemoryEntity).mockResolvedValue(
      entityDetail("feedback:reply-language", {
        eligible: true,
        pinned: false,
        owner: null,
        tokens: 93,
      }),
    );
    const after = { ...NO_PINS, tokens: 93, person_tokens: 93, pins: [REPLY_PERSON] };
    vi.mocked(api.setMemoryPin).mockResolvedValue(after);
    const user = userEvent.setup();
    render(wrap(<MemoryGraphView active />));
    await user.click(await screen.findByText("Reply language"));
    const group = await screen.findByRole("group", { name: "Pinned rules" });
    await user.click(within(group).getByRole("button", { name: "Pin" }));
    await within(group).findByText("Pinned by you");

    vi.mocked(api.fetchMemoryPins).mockResolvedValue(after);
    await user.click(screen.getByRole("button", { name: /Pinned rules/ }));
    const panel = await screen.findByRole("region", { name: "Pinned rules" });

    expect(within(panel).getAllByRole("listitem")).toHaveLength(1);
    expect(within(panel).getByText("93 / 1,500 tokens")).toBeInTheDocument();
  });

  it("says so when nothing is pinned", async () => {
    vi.mocked(api.fetchMemoryPins).mockResolvedValue(NO_PINS);
    const user = userEvent.setup();
    render(wrap(<MemoryGraphView active />));
    const trigger = await screen.findByRole("button", { name: /Pinned rules/ });
    await waitFor(() => expect(trigger).toHaveTextContent("0"));
    await user.click(trigger);
    const panel = await screen.findByRole("region", { name: "Pinned rules" });

    expect(within(panel).getByText("No rules are pinned.")).toBeInTheDocument();
    expect(within(panel).getByText("0 / 1,500 tokens")).toBeInTheDocument();
    expect(within(panel).queryAllByRole("listitem")).toHaveLength(0);
  });

  it("warns when the person's pins exceed the budget", async () => {
    vi.mocked(api.fetchMemoryPins).mockResolvedValue({
      budget: 1500,
      tokens: 1700,
      person_tokens: 1700,
      over_budget: true,
      pins: [{ ...COMMITS_AUTO, tokens: 1700, owner: "person" }],
    });
    const user = userEvent.setup();
    render(wrap(<MemoryGraphView active />));
    const trigger = await screen.findByRole("button", { name: /Pinned rules/ });
    await waitFor(() => expect(trigger).toHaveTextContent("1"));
    await user.click(trigger);
    const panel = await screen.findByRole("region", { name: "Pinned rules" });

    expect(within(panel).getByRole("alert")).toHaveTextContent(
      "The rules you pinned use 1,700 of 1,500 tokens.",
    );
    expect(within(panel).getByText("1,700 / 1,500 tokens")).toBeInTheDocument();
  });
});
