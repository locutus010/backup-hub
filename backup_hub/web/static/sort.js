// Zeilen einer Liste mit dem Griff an eine andere Stelle ziehen, mit Maus, Stift oder Finger.
const EDGE = 70;  // so nah am Fensterrand rollt die Seite mit

// item ist die Zeile. Am Ende sagt finish(true), dass sie jetzt woanders liegt. Escape legt sie zurück.
export function drag(event, item, finish) {
  const list = item.parentElement;
  const grip = event.currentTarget;
  const before = [...list.children];
  const grab = event.clientY - item.getBoundingClientRect().top;
  let y = event.clientY;
  let shift = 0;
  let frame = 0;

  // Verschoben werden die Nachbarn: Bewegt sich die Zeile selbst im Dokument, verliert der Griff die Maus.
  const place = () => {
    const height = item.offsetHeight;
    const middle = (row) => row.getBoundingClientRect().top + row.offsetHeight / 2;
    const top = y - grab;
    for (let next = item.nextElementSibling; next && top + height > middle(next); next = item.nextElementSibling) item.before(next);
    for (let last = item.previousElementSibling; last && top < middle(last); last = item.previousElementSibling) item.after(last);
    const home = item.getBoundingClientRect().top - shift;
    const box = list.getBoundingClientRect();
    shift = Math.min(Math.max(top, box.top), box.bottom - height) - home;
    item.style.transform = `translateY(${shift}px)`;
  };
  let drawn = performance.now();
  const roll = (now) => {
    const step = y < EDGE ? y - EDGE : y > innerHeight - EDGE ? y - innerHeight + EDGE : 0;
    if (step) {
      scrollBy(0, step * Math.min(now - drawn, 60) / 80);  // auf jedem Bildschirm gleich schnell
      place();
    }
    drawn = now;
    frame = requestAnimationFrame(roll);
  };
  const move = (e) => {
    y = e.clientY;
    place();
  };
  const end = (keep) => {
    cancelAnimationFrame(frame);
    grip.removeEventListener("pointermove", move);
    grip.removeEventListener("pointerup", drop);
    grip.removeEventListener("lostpointercapture", cancel);
    removeEventListener("keydown", key);
    item.classList.remove("moving");
    item.style.transform = "";
    if (!keep) list.append(...before);
    finish(before.some((row, i) => row !== list.children[i]));
  };
  const drop = () => end(true);
  const cancel = () => end(false);
  const key = (e) => {
    if (e.key === "Escape") cancel();
  };

  event.preventDefault();  // sonst markiert die Maus Text
  grip.setPointerCapture(event.pointerId);
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", drop);
  grip.addEventListener("lostpointercapture", cancel);
  addEventListener("keydown", key);
  item.classList.add("moving");
  frame = requestAnimationFrame(roll);
}
