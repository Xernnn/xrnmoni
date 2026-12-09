// The usual category rules for a child's devices, added on the Rules page with one tap: no DOM
// here, so node can test it (server/test_web.mjs). App patterns match the Windows, Linux and phone
// names alike (RobloxPlayerBeta.exe, com.discordapp.Discord, "TikTok"); a site takes its subdomains.

export const STARTER = [
  ["app", "*steam*", "Games"], ["site", "steampowered.com", "Games"], ["site", "steamcommunity.com", "Games"],
  ["app", "*roblox*", "Games"], ["site", "roblox.com", "Games"],
  ["app", "*minecraft*", "Games"], ["site", "minecraft.net", "Games"],
  ["app", "epicgameslauncher*", "Games"], ["app", "fortnite*", "Games"], ["site", "epicgames.com", "Games"],
  ["app", "*youtube*", "Video"], ["site", "youtube.com", "Video"],
  ["app", "*netflix*", "Video"], ["site", "netflix.com", "Video"],
  ["app", "*twitch*", "Video"], ["site", "twitch.tv", "Video"],
  ["app", "*tiktok*", "Social"], ["site", "tiktok.com", "Social"],
  ["app", "*instagram*", "Social"], ["site", "instagram.com", "Social"],
  ["app", "*discord*", "Social"], ["site", "discord.com", "Social"],
  ["app", "classroom", "School"], ["site", "classroom.google.com", "School"], ["site", "docs.google.com", "School"],
].map(([kind, pattern, category]) => ({ kind, pattern, category }));

// The starter rules [rules] doesn't have yet (the same kind and pattern), to go after the owner's
// own: the first rule that matches wins, so a rule the owner made for one of these names stays.
export function missingStarter(rules) {
  const have = new Set(rules.map((r) => `${r.kind}:${r.pattern.trim().toLowerCase()}`));
  return STARTER.filter((r) => !have.has(`${r.kind}:${r.pattern}`)).map((r) => ({ ...r }));
}
