// Validate task claims and citations against a local sources.json registry.
const fs = require("fs");
const crypto = require("crypto");

function fail(message) { throw new Error(message); }
function text(value, path) {
  if (typeof value !== "string" || !value.trim()) fail(`${path}: expected a non-empty string`);
  return value;
}
function sha256(value) {
  return crypto.createHash("sha256").update(value.normalize("NFC"), "utf8").digest("hex");
}
function readRegistry(registryPath) {
  let registry;
  try { registry = JSON.parse(fs.readFileSync(registryPath, "utf8")); }
  catch (error) { fail(`sources registry ${registryPath}: ${error.message}`); }
  if (!registry || typeof registry !== "object" || Array.isArray(registry)) fail("sources registry: expected an object");
  if (registry.schema_version !== 1) fail(`sources registry: unsupported schema_version ${registry.schema_version}`);
  for (const name of ["sources", "claims", "evidence", "decisions"]) {
    if (!Array.isArray(registry[name])) fail(`sources registry.${name}: expected an array`);
  }
  return registry;
}
function indexById(items, name) {
  const index = new Map();
  items.forEach((item, position) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) fail(`sources registry.${name}[${position}]: expected an object`);
    text(item.id, `sources registry.${name}[${position}].id`);
    if (index.has(item.id)) fail(`sources registry.${name}: duplicate id ${item.id}`);
    index.set(item.id, item);
  });
  return index;
}
function validateParagraph(paragraph, path, paragraphs, citations) {
  if (typeof paragraph === "string") return;
  if (!paragraph || typeof paragraph !== "object" || Array.isArray(paragraph)) fail(`${path}: expected a string or object`);
  const paragraphId = text(paragraph.id, `${path}.id`);
  const paragraphText = text(paragraph.text, `${path}.text`);
  if (paragraphs.has(paragraphId)) fail(`duplicate paragraph id: ${paragraphId}`);
  const paragraphRecord = { text: paragraphText, claims: new Map() };
  paragraphs.set(paragraphId, paragraphRecord);
  (paragraph.claims || []).forEach((claim, index) => {
    const claimPath = `${path}.claims[${index}]`;
    if (!claim || typeof claim !== "object" || Array.isArray(claim)) fail(`${claimPath}: expected an object`);
    const claimId = text(claim.id, `${claimPath}.id`);
    const claimText = text(claim.text, `${claimPath}.text`);
    const units = Array.from(paragraphText);
    const span = claim.span;
    if (!Array.isArray(span) || span.length !== 2 || !span.every(Number.isInteger)) fail(`${claimPath}.span: expected [start, end] integer offsets`);
    if (span[0] < 0 || span[1] < span[0] || span[1] > units.length) fail(`${claimPath}.span: outside paragraph text`);
    if (units.slice(span[0], span[1]).join("") !== claimText) fail(`${claimPath}.span: text does not match claim`);
    if (paragraphRecord.claims.has(claimId)) fail(`duplicate claim id: ${claimId}`);
    paragraphRecord.claims.set(claimId, { paragraphId, paragraphText, claimText, span });
  });
  (paragraph.citations || []).forEach((citation, citationIndex) => {
      const citationPath = `${path}.citations[${citationIndex}]`;
      if (!citation || typeof citation !== "object" || Array.isArray(citation)) fail(`${citationPath}: expected an object`);
      const citationId = text(citation.id, `${citationPath}.id`);
      if (citations.has(citationId)) fail(`duplicate citation id: ${citationId}`);
      const evidenceId = text(citation.evidence_id, `${citationPath}.evidence_id`);
      const claimRecord = paragraphRecord.claims.get(citation.claim_id);
      if (!claimRecord) fail(`${citationPath}.claim_id: claim is not declared in this paragraph`);
      if (!Number.isInteger(citation.after) || citation.after < claimRecord.span[0] || citation.after > claimRecord.span[1]) fail(`${citationPath}.after: must be inside the claim span`);
      citations.set(citationId, { claimId: citation.claim_id, evidenceId, paragraphId, paragraphText, claimText: claimRecord.claimText });
  });
}
function validateTaskRegistry(spec, registryPath) {
  const registry = readRegistry(registryPath);
  const sources = indexById(registry.sources, "sources");
  const claims = indexById(registry.claims, "claims");
  const evidence = indexById(registry.evidence, "evidence");
  const decisions = indexById(registry.decisions, "decisions");
  const paragraphs = new Map();
  const citations = new Map();
  const visit = (values, prefix) => (Array.isArray(values) ? values : []).forEach((paragraph, index) => validateParagraph(paragraph, `${prefix}[${index}]`, paragraphs, citations));
  visit(spec.introduction, "introduction"); visit(spec.conclusion, "conclusion");
  (spec.chapters || []).forEach((chapter, i) => { visit(chapter.paragraphs, `chapters[${i}].paragraphs`); (chapter.subsections || []).forEach((section, j) => visit(section.paragraphs, `chapters[${i}].subsections[${j}].paragraphs`)); });
  (spec.appendices || []).forEach((appendix, i) => visit(appendix.paragraphs, `appendices[${i}].paragraphs`));
  for (const citation of citations.values()) {
    const claim = claims.get(citation.claimId); const evidenceItem = evidence.get(citation.evidenceId);
    if (!claim) fail(`claim ${citation.claimId}: not found in sources registry`);
    if (!evidenceItem) fail(`evidence ${citation.evidenceId}: not found in sources registry`);
    const source = sources.get(evidenceItem.source_id);
    if (!source) fail(`evidence ${citation.evidenceId}: source is not found in sources registry`);
    if (!(source.versions || []).some((version) => version.version_id === evidenceItem.version_id)) fail(`evidence ${citation.evidenceId}: version is not found under its source`);
    const decision = [...decisions.values()].find((item) => item.claim_id === citation.claimId && item.evidence_id === citation.evidenceId);
    if (!decision) fail(`citation ${citation.claimId}/${citation.evidenceId}: no registry decision`);
    if (decision.status !== "confirmed") fail(`citation ${citation.claimId}/${citation.evidenceId}: decision is ${decision.status}, not confirmed`);
    if (decision.source_id !== evidenceItem.source_id || decision.version_id !== evidenceItem.version_id) fail(`citation ${citation.claimId}/${citation.evidenceId}: decision source/version differs from evidence`);
    if (claim.paragraph_id !== citation.paragraphId || claim.text !== citation.claimText) fail(`claim ${citation.claimId}: task text differs from registry`);
    if (claim.paragraph_sha256 !== sha256(citation.paragraphText) || decision.paragraph_sha256 !== sha256(citation.paragraphText)) fail(`claim ${citation.claimId}: paragraph fingerprint is stale`);
    if (decision.claim_sha256 !== sha256(citation.claimText)) fail(`claim ${citation.claimId}: claim fingerprint is stale`);
    if (decision.evidence_sha256 !== evidenceItem.sha256) fail(`evidence ${citation.evidenceId}: evidence fingerprint is stale`);
  }
}
module.exports = { validateTaskRegistry };
