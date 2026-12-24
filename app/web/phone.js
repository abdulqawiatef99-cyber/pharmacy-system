// The page of the square code (phone.html). It asks the program itself over the secure connection: when that answers, this
// phone already trusts the pharmacy's certificate and the program opens; until then it shows the steps, and asks again.
const said = (name) => document.querySelector(`meta[name="phone-${name}"]`).content;
const ways = said("ways").split(" ").filter(Boolean), secure = said("secure") === "1";
const show = (id) => { for (const x of ["wait", "ready", "cert", "old"]) document.getElementById(x).hidden = x !== id; };
const go = (way) => { document.getElementById("open").href = way; show("ready"); location.replace(way); };
async function answers(way) {
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 4000);
  try { await fetch(`${way}api/health`, { mode: "no-cors", cache: "no-store", signal: stop.signal }); return true; }
  catch { return false; }
  finally { clearTimeout(timer); }
}
async function look() {
  if (!secure) { go(ways[0]); return; }
  const known = await Promise.all(ways.map(answers)), at = known.indexOf(true);      // the PC's name before its number
  if (at >= 0) { go(ways[at]); return; }
  show(document.getElementById("ca").getAttribute("href") ? "cert" : "old");
  setTimeout(look, 3000);
}
look();
