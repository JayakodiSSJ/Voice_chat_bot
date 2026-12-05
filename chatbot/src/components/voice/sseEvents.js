// Reads a server-sent-events response ("data: {json}" blocks separated by a blank line)
// and yields each parsed event as it arrives.

export const parseSseBlock = (block) => {
  const data = String(block || "")
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).replace(/^ /, ""))
    .join("\n");
  if (!data) return null;
  try {
    return JSON.parse(data);
  } catch {
    return null;
  }
};

export async function* readSseEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let end = buffer.indexOf("\n\n");
      while (end !== -1) {
        const event = parseSseBlock(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (event) yield event;
        end = buffer.indexOf("\n\n");
      }
    }
    buffer += decoder.decode();
    const last = parseSseBlock(buffer.replace(/\r\n/g, "\n"));
    if (last) yield last;
  } finally {
    reader.cancel().catch(() => {});
  }
}
