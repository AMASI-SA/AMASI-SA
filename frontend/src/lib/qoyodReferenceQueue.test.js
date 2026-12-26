import { queueReferenceGroups } from "./qoyodManualSendJobs";
import api from "./api";

jest.mock("./api", () => ({ post: jest.fn() }));
const list = ["11", "12", "13", "14", "15"];
const ack = url => ({ data: { ok: true, job: {
  order_number: url.split("/").at(-2), id: url, operation: "review_reference", status: "queued",
} } });
const run = (scope = list, overrides = {}) => queueReferenceGroups(scope, {
  eligible: () => list, signal: new AbortController().signal, progress: jest.fn(), ...overrides,
});
beforeEach(() => api.post.mockReset().mockImplementation(ack));
test("only prepaid review, bounded successive groups and durable acknowledgements", async () => {
  const progress = jest.fn();
  await run(list, { progress });
  expect(progress.mock.calls).toEqual([[3,5],[5,5]]);
  expect(api.post.mock.calls.map(c => c[0])).toEqual(list.map(n =>
    `/integrations/qoyod/manual/send-prepaid/${n}/review-reference`));
});
test("no request for duplicates or excluded references", async () => {
  for (const scope of [[], ["11","11"], ["11","99"], Array(301).fill("11")])
    await expect(run(scope)).rejects.toThrow();
  expect(api.post).not.toHaveBeenCalled();
});
test("no replay or next group after unknown acknowledgement", async () => {
  api.post.mockRejectedValueOnce(new Error("timeout"));
  await expect(run()).rejects.toThrow();
  expect(api.post).toHaveBeenCalledTimes(3);
});
test("stale proof stops further admission", async () => {
  const eligible = jest.fn().mockReturnValueOnce(list).mockReturnValueOnce(list).mockReturnValue([]);
  await expect(run(list, { eligible })).rejects.toThrow();
  expect(api.post).toHaveBeenCalledTimes(3);
});
test("wrong order in response stops admission", async () => {
  api.post.mockReturnValueOnce(ack("/99/review-reference"));
  await expect(run()).rejects.toThrow();
  expect(api.post).toHaveBeenCalledTimes(3);
});

test("interrupted jobs never enter the ordinary retry route", async () => {
  await run(["11"], { interrupted: true });
  expect(api.post.mock.calls[0][0]).toBe("/integrations/qoyod/manual/send-prepaid/11/review-interruption");
});
