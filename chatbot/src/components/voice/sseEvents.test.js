import { parseSseBlock, readSseEvents } from "./sseEvents";

const responseFrom = (chunks) => {
  const encoder = new TextEncoder();
  let index = 0;
  return {
    body: {
      getReader: () => ({
        read: async () =>
          index < chunks.length ? { value: encoder.encode(chunks[index++]), done: false } : { done: true },
        cancel: async () => {},
      }),
    },
  };
};

const collect = async (response) => {
  const events = [];
  for await (const event of readSseEvents(response)) events.push(event);
  return events;
};

test("parses a data block and ignores comments", () => {
  expect(parseSseBlock(': ping\ndata: {"event":"sentence","text":"Hi"}')).toEqual({ event: "sentence", text: "Hi" });
  expect(parseSseBlock("data: not json")).toBeNull();
  expect(parseSseBlock("")).toBeNull();
});

test("yields events split across network chunks, including Sinhala text", async () => {
  const a = 'data: {"event":"sentence","text":"ආයුබෝ';
  const b = 'වන්."}\n\ndata: {"event":"done","answer":"x"}\n\n';
  expect(await collect(responseFrom([a, b]))).toEqual([
    { event: "sentence", text: "ආයුබෝවන්." },
    { event: "done", answer: "x" },
  ]);
});

test("yields a final event that has no trailing blank line", async () => {
  expect(await collect(responseFrom(['data: {"event":"done"}']))).toEqual([{ event: "done" }]);
});
