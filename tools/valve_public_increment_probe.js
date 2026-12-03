'use strict';

/*
 * Offline probe for Valve's public economy_common.js no-cap inversion path.
 * The input file must already have been fetched separately; this script performs
 * no network access and uses only synthetic integer minor-unit totals.
 */

const crypto = require('crypto');
const fs = require('fs');
const vm = require('vm');

const sourcePath = process.argv[2];
if (!sourcePath) {
  console.error('usage: node tools/valve_public_increment_probe.js /path/to/economy_common.js');
  process.exit(2);
}

const source = fs.readFileSync(sourcePath, 'utf8');
const context = { console, Math, parseInt, parseFloat, isNaN };
vm.createContext(context);
vm.runInContext(source, context, { filename: sourcePath });

const publisherFee = { fee_rate: 0.10, fee_cap: 0 };
const platformFee = { fee_rate: 0.05, fee_cap: 0 };
const marketMinimum = 1;
const totalLo = 3;
const totalHi = 10000;
const systematicIncrements = Array.from({ length: 100 }, (_, index) => index + 2);
const oversizeIncrements = [200, 500, 1000, 5000, 10000];
const increments = systematicIncrements.concat(oversizeIncrements);

function wallet(increment) {
  return {
    wallet_currency_increment: increment,
    wallet_market_minimum: marketMinimum,
  };
}

function forward(base, increment) {
  return context.GetPurchasePrice(base, publisherFee, platformFee, wallet(increment));
}

// Instrumented copy of the no-cap path in GetListingPriceFromTotal. Every
// candidate is compared with the actual public function below; the copy exists
// only to expose termination and correction-step counts.
function instrumentedInverse(total, increment) {
  const rgWallet = wallet(increment);
  const nIncrement = parseInt(rgWallet['wallet_currency_increment'] ?? 1);
  const nFloor = parseInt(rgWallet['wallet_market_minimum'] ?? 1);
  const fPubRate = parseFloat(publisherFee.fee_rate);
  const nPubCap = parseInt(publisherFee.fee_cap);
  const fPlatformRate = parseFloat(platformFee.fee_rate);
  const nPlatformCap = parseInt(platformFee.fee_cap);

  const initialGuess = Math.floor(total / (1.0 + fPubRate + fPlatformRate));
  const maxBase = total - (2 * nFloor);
  let base = context.ToValidMarketPrice(Math.min(initialGuess, maxBase), rgWallet);
  let platformFeeValue = context.CalculateSingleFee(base, fPlatformRate, nPlatformCap, rgWallet);
  let platformFeeMax = (nPlatformCap > 0 && platformFeeValue >= nPlatformCap);
  let publisherFeeValue = context.CalculateSingleFee(base, fPubRate, nPubCap, rgWallet);
  let publisherFeeMax = (nPubCap > 0 && publisherFeeValue >= nPubCap);

  if (platformFeeMax !== publisherFeeMax) {
    if (platformFeeMax) {
      base = Math.floor((total - platformFeeValue) / (1.0 + publisherFee.fee_rate));
      publisherFeeValue = context.CalculateSingleFee(base, fPubRate, nPubCap, rgWallet);
      publisherFeeMax = (nPubCap > 0 && publisherFeeValue >= nPubCap);
    }
    if (publisherFeeMax) {
      base = Math.floor((total - publisherFeeValue) / (1.0 + fPlatformRate));
      platformFeeValue = context.CalculateSingleFee(base, fPlatformRate, nPlatformCap, rgWallet);
      platformFeeMax = (nPlatformCap > 0 && platformFeeValue >= nPlatformCap);
    }
  }
  if (publisherFeeMax && platformFeeMax) {
    base = total - (platformFeeValue + publisherFeeValue);
  }

  let correctionSteps = 0;
  let termination = 'loop_exhaustion';
  const sequence = [];
  for (let i = 0; i < 3; i++) {
    const calculated = context.GetPurchasePrice(base, publisherFee, platformFee, rgWallet);
    sequence.push([base, calculated]);
    if (calculated === total) {
      termination = 'exact';
      break;
    }
    if (calculated < total) {
      base += nIncrement;
      correctionSteps += 1;
    } else {
      base -= nIncrement;
      termination = 'overshot_break';
      break;
    }
  }

  const candidate = Math.max(nFloor, base);
  return {
    candidate,
    correctionSteps,
    termination,
    initialGuess,
    sequence,
    forward: forward(candidate, increment),
  };
}

function emptyCounts() {
  return {
    cases: 0,
    verified_exact: 0,
    verify_failed: 0,
    exact_terminations: 0,
    overshot_breaks: 0,
    loop_exhaustions: 0,
    max_correction_steps: 0,
  };
}

function addCase(target, probe) {
  target.cases += 1;
  if (probe.forward === probe.total) target.verified_exact += 1;
  else target.verify_failed += 1;
  if (probe.termination === 'exact') target.exact_terminations += 1;
  else if (probe.termination === 'overshot_break') target.overshot_breaks += 1;
  else target.loop_exhaustions += 1;
  target.max_correction_steps = Math.max(target.max_correction_steps, probe.correctionSteps);
}

const aggregate = emptyCounts();
aggregate.instrumented_candidate_mismatches = 0;
const stepDistribution = {};
const perIncrement = {};
const examples = {};
const namedExamples = [];
let firstMismatch = null;

for (const increment of increments) {
  const incrementCounts = emptyCounts();
  for (let total = totalLo; total <= totalHi; total++) {
    const actual = context.GetListingPriceFromTotal(total, publisherFee, platformFee, wallet(increment));
    const probe = { total, ...instrumentedInverse(total, increment) };
    if (actual !== probe.candidate) {
      aggregate.instrumented_candidate_mismatches += 1;
      if (!firstMismatch) {
        firstMismatch = { increment, total, actual, instrumented: probe.candidate };
      }
    }
    addCase(incrementCounts, probe);
    addCase(aggregate, probe);
    stepDistribution[probe.correctionSteps] = (stepDistribution[probe.correctionSteps] || 0) + 1;
    if (!examples[probe.termination]) {
      examples[probe.termination] = { increment, ...probe };
    }
    if ((increment === 2 && total === 82) || ([40, 100, 1000].includes(increment) && total === 3 * increment)) {
      namedExamples.push({
        increment,
        total,
        increment_base_forward: forward(increment, increment),
        ...probe,
      });
    }
  }
  perIncrement[increment] = incrementCounts;
}

const selectedKeys = [
  '2', '3', '4', '5', '10', '20', '39', '40',
  '50', '100', '101', '200', '500', '1000', '5000', '10000',
];
const result = {
  source_sha256: crypto.createHash('sha256').update(source).digest('hex'),
  source_bytes: Buffer.byteLength(source),
  node_version: process.version,
  domain: {
    buyer_total_minor_units: [totalLo, totalHi],
    systematic_increments: [2, 101],
    oversize_increments: oversizeIncrements,
    market_minimum: marketMinimum,
    publisher_fee_rate: 0.10,
    platform_fee_rate: 0.05,
    caps: 'none',
  },
  aggregate,
  step_distribution: stepDistribution,
  termination_examples: examples,
  named_examples: namedExamples,
  per_increment_selected: Object.fromEntries(selectedKeys.map((key) => [key, perIncrement[key]])),
  first_mismatch: firstMismatch,
};

console.log(JSON.stringify(result, null, 2));
