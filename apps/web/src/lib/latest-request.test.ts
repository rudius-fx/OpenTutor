import { describe, expect, it } from "vitest";
import { createRequestSequencer } from "./latest-request";

describe("createRequestSequencer", () => {
  it("accepts the only request that ever started", () => {
    const seq = createRequestSequencer();
    const ticket = seq.begin();

    expect(seq.isLatest(ticket)).toBe(true);
  });

  it("rejects a ticket once a newer request has started", () => {
    const seq = createRequestSequencer();
    const first = seq.begin();
    const second = seq.begin();

    expect(seq.isLatest(first)).toBe(false);
    expect(seq.isLatest(second)).toBe(true);
  });

  it("only ever honours the most recently started request", () => {
    const seq = createRequestSequencer();
    const tickets = [seq.begin(), seq.begin(), seq.begin()];

    expect(tickets.filter((ticket) => seq.isLatest(ticket))).toEqual([tickets[2]]);
  });

  it("keeps instances independent, so one loader cannot cancel another", () => {
    const a = createRequestSequencer();
    const b = createRequestSequencer();
    const fromA = a.begin();

    b.begin();

    expect(a.isLatest(fromA)).toBe(true);
  });
});
