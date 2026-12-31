// All trained data is local. A PDF gets one OCR worker, reused across its pages.
const { createWorker, PSM } = require("tesseract.js");
const fs = require("node:fs");
const path = require("node:path");

async function read() {
  const langPath = path.join(__dirname, "node_modules", ".tessdata");
  fs.mkdirSync(langPath, { recursive: true });
  for (const code of ["ben", "eng"]) {
    const filename = code + ".traineddata.gz";
    const target = path.join(langPath, filename);
    const source = path.join(
      __dirname,
      "node_modules",
      "@tesseract.js-data",
      code,
      "4.0.0_best_int",
      filename,
    );
    if (!fs.existsSync(target)) fs.copyFileSync(source, target);
  }
  const worker = await createWorker("ben+eng", 1, {
    langPath,
    cacheMethod: "none",
  });
  try {
    await worker.setParameters({ tessedit_pageseg_mode: PSM.SINGLE_BLOCK });
    for (const filename of process.argv.slice(2)) {
      const { data } = await worker.recognize(filename);
      console.log(
        JSON.stringify({ text: data.text, confidence: data.confidence }),
      );
    }
  } finally {
    await worker.terminate();
  }
}
read().catch((e) => {
  console.error(e.message);
  process.exit(1);
});
