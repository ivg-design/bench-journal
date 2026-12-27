// Suites that mutate sessions, calibration profiles or instruments must never run against a user's app.
export async function requireEmulators(base) {
  const url = new URL(base);
  if (url.origin !== base || url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || !url.port || url.port === '8787')
    throw new Error('Use an isolated loopback test server on a separate port');
  let state;
  for (let attempt = 0; attempt <= 40; attempt++) {
    state = await (await fetch(base + '/api/state', { redirect: 'error' })).json();
    if (state.dps?.connected && state.o2?.connected) break;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  for (const kind of ['dps', 'o2']) {
    const link = state.link?.[kind], port = state[kind]?.status?.port;
    if (!state[kind]?.connected || !/^\/dev\/ttys\d+$/.test(port) || link?.mode !== 'direct'
      || link.port !== port || !link.emulator || link.settings?.auto_connect !== false)
      throw new Error('Start tests/testserver_up.sh with both PTY emulators first');
  }
  return state;
}
