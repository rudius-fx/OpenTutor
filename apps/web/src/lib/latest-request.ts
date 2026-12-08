/**
 * Guards a re-entrant loader against a stale response overwriting a newer one.
 *
 * The today queue loads on mount, on the refresh button and on the retry
 * button, so two requests can be in flight and finish out of order. Each
 * request takes a ticket; only the ticket of the most recently *started*
 * request is allowed to write state. "Last started wins", not "last finished".
 */
export interface RequestSequencer {
  /** Take a ticket for a request that is about to start. */
  begin(): number;
  /** True when no newer request has started since `ticket` was taken. */
  isLatest(ticket: number): boolean;
}

export function createRequestSequencer(): RequestSequencer {
  let latest = 0;
  return {
    begin() {
      latest += 1;
      return latest;
    },
    isLatest(ticket) {
      return ticket === latest;
    },
  };
}
