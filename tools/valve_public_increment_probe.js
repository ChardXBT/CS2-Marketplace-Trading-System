'use strict';

/*
 * Offline probe for Valve's public economy_common.js inversion paths.
 * The input file must already have been fetched separately; this script performs
 * no network access and uses only synthetic integer minor-unit totals. Positive
 * fee caps are synthetic fixtures and do not represent real provider cap values.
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

const marketMinimum = 1;
const totalLo = 3;
const totalHi = 10000;
const systematicIncrements = Array.from({ length: 100 }, (_, index) => index + 2);
const oversizeIncrements = [200, 500, 1000, 5000, 10000];
const increments = systematicIncrements.concat(oversizeIncrements);

function capScenarios(increment) {
  return [
    ['uncapped-control', 0, 0],
    ['publisher-cap-1', 1, 0],
    ['platform-cap-1', 0, 1],
    ['both-caps-1', 1, 1],
    ['publisher-cap-increment', increment, 0],
    ['platform-cap-increment', 0, increment],
    ['both-caps-increment', increment, increment],
    ['publisher-cap-i-platform-cap-i-plus-1', increment, increment + 1],
    ['publisher-cap-i-plus-1-platform-cap-i', increment + 1, increment],
  ].map(([name, publisherCap, platformCap]) => ({ name, publisherCap, platformCap }));
}

function wallet(increment) {
  return {
    wallet_currency_increment: increment,
    wallet_market_minimum: marketMinimum,
  };
}

function fees(publisherCap, platformCap) {
  return {
    publisherFee: { fee_rate: 0.10, fee_cap: publisherCap },
    platformFee: { fee_rate: 0.05, fee_cap: platformCap },
  };
}

function forward(base, increment, publisherFee, platformFee) {
  return context.GetPurchasePrice(base, publisherFee, platformFee, wallet(increment));
}

function canonicalBaseValues(increment, maxTotal) {
  const values = [marketMinimum];
  for (let base = increment; base <= maxTotal; base += increment) values.push(base);
  return values;
}

function arbitraryPositiveBaseValues(maxTotal) {
  return Array.from({ length: maxTotal - marketMinimum + 1 }, (_, index) => index + marketMinimum);
}

function forwardReachability(baseValues, increment, publisherFee, platformFee) {
  const byTotal = new Map();
  for (const base of baseValues) {
    const total = forward(base, increment, publisherFee, platformFee);
    if (total >= totalLo && total <= totalHi && !byTotal.has(total)) byTotal.set(total, base);
  }
  return byTotal;
}

function reachabilityClassification(total, canonical, arbitrary) {
  const inCanonical = canonical.has(total);
  const inArbitrary = arbitrary.has(total);
  if (inCanonical && inArbitrary) return 'canonical_and_arbitrary';
  if (inCanonical) return 'canonical_only';
  if (inArbitrary) return 'arbitrary_only';
  return 'unreachable_either_way';
}

function emptyReachabilityCounts() {
  return {
    cases: 0,
    canonical_reachable: 0,
    arbitrary_reachable: 0,
    canonical_and_arbitrary_reachable: 0,
    canonical_only_reachable: 0,
    arbitrary_only_reachable: 0,
    unreachable_either_way: 0,
    first_arbitrary_only: null,
    first_canonical_only: null,
    first_unreachable_either_way: null,
  };
}

function compareReachabilityModels(canonical, arbitrary) {
  const counts = emptyReachabilityCounts();
  for (let total = totalLo; total <= totalHi; total++) {
    counts.cases += 1;
    const classification = reachabilityClassification(total, canonical, arbitrary);
    if (canonical.has(total)) counts.canonical_reachable += 1;
    if (arbitrary.has(total)) counts.arbitrary_reachable += 1;
    if (classification === 'canonical_and_arbitrary') counts.canonical_and_arbitrary_reachable += 1;
    if (classification === 'canonical_only') {
      counts.canonical_only_reachable += 1;
      if (!counts.first_canonical_only) {
        counts.first_canonical_only = { total, canonical_base: canonical.get(total) };
      }
    }
    if (classification === 'arbitrary_only') {
      counts.arbitrary_only_reachable += 1;
      if (!counts.first_arbitrary_only) {
        counts.first_arbitrary_only = { total, arbitrary_base: arbitrary.get(total) };
      }
    }
    if (classification === 'unreachable_either_way') {
      counts.unreachable_either_way += 1;
      if (!counts.first_unreachable_either_way) counts.first_unreachable_either_way = { total };
    }
  }
  return counts;
}

function addReachabilityCounts(target, part, increment, scenarioName) {
  for (const key of [
    'cases',
    'canonical_reachable',
    'arbitrary_reachable',
    'canonical_and_arbitrary_reachable',
    'canonical_only_reachable',
    'arbitrary_only_reachable',
    'unreachable_either_way',
  ]) {
    target[key] += part[key];
  }
  for (const key of ['first_arbitrary_only', 'first_canonical_only', 'first_unreachable_either_way']) {
    if (!target[key] && part[key]) target[key] = { ...part[key], increment, scenario: scenarioName };
  }
}

function branchName(publisherCapped, platformCapped) {
  if (publisherCapped && platformCapped) return 'both_capped';
  if (publisherCapped) return 'publisher_only';
  if (platformCapped) return 'platform_only';
  return 'uncapped';
}

// Instrumented copy of GetListingPriceFromTotal. Every candidate is compared
// with the actual public function below; the copy exists only to expose
// termination, initial branch, and correction-step counts.
function instrumentedInverse(total, increment, publisherCap, platformCap) {
  const { publisherFee, platformFee } = fees(publisherCap, platformCap);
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
  const initialBranch = branchName(publisherFeeMax, platformFeeMax);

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
    initialBranch,
    initialGuess,
    sequence,
    forward: forward(candidate, increment, publisherFee, platformFee),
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
    noncanonical_exact_candidates: 0,
  };
}

function emptyBranchCounts() {
  return {
    uncapped: 0,
    publisher_only: 0,
    platform_only: 0,
    both_capped: 0,
  };
}

function addCase(target, probe, increment) {
  target.cases += 1;
  if (probe.forward === probe.total) {
    target.verified_exact += 1;
    if (probe.candidate !== marketMinimum && probe.candidate % increment !== 0) {
      target.noncanonical_exact_candidates += 1;
    }
  } else {
    target.verify_failed += 1;
  }
  if (probe.termination === 'exact') target.exact_terminations += 1;
  else if (probe.termination === 'overshot_break') target.overshot_breaks += 1;
  else target.loop_exhaustions += 1;
  target.max_correction_steps = Math.max(target.max_correction_steps, probe.correctionSteps);
}

const aggregate = emptyCounts();
aggregate.instrumented_candidate_mismatches = 0;
const positiveBaseReachabilityAggregate = emptyReachabilityCounts();
positiveBaseReachabilityAggregate.base_input_cases = 0;
const branchAggregate = emptyBranchCounts();
const stepDistribution = {};
const examples = {};
const namedExamples = [];
const scenarioAggregates = {};
let firstMismatch = null;

const namedKeys = new Set([
  '2:82:0:0',
  '40:120:0:0',
  '100:300:0:0',
  '1000:3000:0:0',
  '10:31:0:1',
  '10:51:1:0',
  '10:32:1:1',
  '2:42:1:0',
  '2:34:3:2',
  '39:79:39:39',
  '40:42:40:40',
  '11:419:0:1',
]);

function positiveBaseExample(total, increment, publisherCap, platformCap) {
  const { publisherFee, platformFee } = fees(publisherCap, platformCap);
  const canonical = forwardReachability(
    canonicalBaseValues(increment, totalHi),
    increment,
    publisherFee,
    platformFee,
  );
  const arbitrary = forwardReachability(
    arbitraryPositiveBaseValues(totalHi),
    increment,
    publisherFee,
    platformFee,
  );
  const probe = { total, ...instrumentedInverse(total, increment, publisherCap, platformCap) };
  return {
    total,
    increment,
    publisher_cap: publisherCap,
    platform_cap: platformCap,
    classification: reachabilityClassification(total, canonical, arbitrary),
    canonical_reachable: canonical.has(total),
    arbitrary_reachable: arbitrary.has(total),
    arbitrary_base: arbitrary.has(total) ? arbitrary.get(total) : null,
    inverse_candidate: probe.candidate,
    inverse_forward: probe.forward,
    inverse_exact: probe.forward === total,
    inverse_candidate_is_canonical: probe.candidate === marketMinimum || probe.candidate % increment === 0,
    inverse_termination: probe.termination,
  };
}

for (const increment of increments) {
  for (const scenario of capScenarios(increment)) {
    const scenarioCounts = emptyCounts();
    const scenarioBranches = emptyBranchCounts();
    const { publisherFee, platformFee } = fees(scenario.publisherCap, scenario.platformCap);
    const canonicalReachability = forwardReachability(
      canonicalBaseValues(increment, totalHi),
      increment,
      publisherFee,
      platformFee,
    );
    const arbitraryBases = arbitraryPositiveBaseValues(totalHi);
    const arbitraryReachability = forwardReachability(
      arbitraryBases,
      increment,
      publisherFee,
      platformFee,
    );
    positiveBaseReachabilityAggregate.base_input_cases += arbitraryBases.length;
    const reachability = compareReachabilityModels(canonicalReachability, arbitraryReachability);
    addReachabilityCounts(
      positiveBaseReachabilityAggregate,
      reachability,
      increment,
      scenario.name,
    );
    for (let total = totalLo; total <= totalHi; total++) {
      const actual = context.GetListingPriceFromTotal(
        total,
        publisherFee,
        platformFee,
        wallet(increment),
      );
      const probe = { total, ...instrumentedInverse(total, increment, scenario.publisherCap, scenario.platformCap) };
      if (actual !== probe.candidate) {
        aggregate.instrumented_candidate_mismatches += 1;
        if (!firstMismatch) {
          firstMismatch = {
            increment,
            total,
            scenario: scenario.name,
            actual,
            instrumented: probe.candidate,
          };
        }
      }
      addCase(scenarioCounts, probe, increment);
      addCase(aggregate, probe, increment);
      scenarioBranches[probe.initialBranch] += 1;
      branchAggregate[probe.initialBranch] += 1;
      stepDistribution[probe.correctionSteps] = (stepDistribution[probe.correctionSteps] || 0) + 1;
      if (!examples[probe.termination]) {
        examples[probe.termination] = { increment, scenario: scenario.name, ...probe };
      }
      if (namedKeys.has(`${increment}:${total}:${scenario.publisherCap}:${scenario.platformCap}`)) {
        namedExamples.push({
          increment,
          total,
          scenario: scenario.name,
          publisher_cap: scenario.publisherCap,
          platform_cap: scenario.platformCap,
          ...probe,
        });
      }
    }
    scenarioAggregates[`${increment}:${scenario.name}`] = {
      ...scenarioCounts,
      initial_branches: scenarioBranches,
      positive_base_reachability: reachability,
    };
  }
}

const selectedKeys = [];
for (const increment of [2, 3, 10, 20, 39, 40, 100, 1000]) {
  for (const scenario of capScenarios(increment)) {
    selectedKeys.push(`${increment}:${scenario.name}`);
  }
}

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
    cap_scenarios: capScenarios(2).map((scenario) => scenario.name),
    positive_base_inputs: [marketMinimum, totalHi],
    caps: 'synthetic positive fixtures plus uncapped control; no real provider values',
  },
  aggregate,
  positive_base_reachability: positiveBaseReachabilityAggregate,
  positive_base_named_examples: [
    positiveBaseExample(22, 2, 0, 0),
    positiveBaseExample(5, 2, 0, 0),
    positiveBaseExample(42, 2, 1, 0),
  ],
  initial_branches: branchAggregate,
  step_distribution: stepDistribution,
  termination_examples: examples,
  named_examples: namedExamples,
  per_scenario_selected: Object.fromEntries(selectedKeys.map((key) => [key, scenarioAggregates[key]])),
  first_mismatch: firstMismatch,
};

console.log(JSON.stringify(result, null, 2));
