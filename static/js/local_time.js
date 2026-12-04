const options = {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
};
const minuteFormat = new Intl.DateTimeFormat(undefined, options);
const secondFormat = new Intl.DateTimeFormat(undefined, { ...options, second: "2-digit" });

export function formatUtcTime(value, seconds = false) {
  // The ballot API uses naive UTC. Mark it explicitly before Date parses it.
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(\.\d+)?Z?$/.exec(value);
  if (!match) return null;
  const [, date, time, fraction = ""] = match;
  const instant = new Date(`${date}T${time}${fraction.slice(0, 4)}Z`);
  if (Number.isNaN(instant.getTime())) return null;
  return (seconds ? secondFormat : minuteFormat).format(instant);
}

for (const time of document.querySelectorAll("time[data-local-time]")) {
  const label = formatUtcTime(time.dateTime, time.dataset.localTime === "seconds");
  if (label !== null) time.textContent = label;
}
