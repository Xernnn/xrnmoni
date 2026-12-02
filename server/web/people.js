// What the People page says about each person: no DOM here, so node can test it (server/test_web.mjs).

// The owner, a monitor (who watches), or a name in the hub's users file that opens no dashboard:
// one made on the server with `user add` and never added on People, who gets "No access".
export function role(person) {
  if (person.owner) return "you · owner";
  return person.watches === false ? "no access" : "monitor";
}
