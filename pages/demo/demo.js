const element = (id) => document.getElementById(id);
const steps = [
  ["Post as Alan", "Post to timeline", "/api/v1/statuses", "Alan’s post is visible to Grace."],
  ["Report as Grace", "Report spam", "/api/v1/reports", "A report is waiting for review."],
  [
    "Review as Ada",
    "Resolve report",
    "/api/v1/admin/reports/1/resolve",
    "Ada closed the report. The post stays up.",
  ],
];
let step = 0;

function render() {
  const done = step === steps.length;
  element("progress").textContent = done ? "Complete" : `Step ${step + 1} of ${steps.length}`;
  element("title").textContent = done ? "Report resolved" : steps[step][0];
  element("next").hidden = done;
  if (!done) element("next").textContent = steps[step][1];
  element("message").disabled = step !== 0;
  element("message").hidden = element("prompt").hidden = step !== 0;
  element("post").hidden = step === 0;
  element("empty").hidden = step !== 0;
  element("report").hidden = step < 2;
  element("report").textContent = done
    ? "The report left Ada’s open queue. Resolving a report doesn’t delete the post."
    : "Grace reported this post as spam.";
}

element("action").addEventListener("submit", (event) => {
  event.preventDefault();
  if (step === steps.length) return;
  const message = element("message");
  if (!step && !message.value.trim()) {
    message.value = "";
    message.reportValidity();
    return;
  }
  element("content").textContent = message.value;
  const item = document.createElement("li");
  const endpoint = document.createElement("code");
  endpoint.textContent = "POST " + steps[step][2];
  item.append(endpoint, steps[step][3]);
  element("requests").append(item);
  step++;
  render();
  if (step === steps.length) element("restart").focus();
});

element("restart").addEventListener("click", () => {
  step = 0;
  element("action").reset();
  element("content").textContent = "";
  element("requests").replaceChildren();
  render();
  element("message").focus();
});
render();
