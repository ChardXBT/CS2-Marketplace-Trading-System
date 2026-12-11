'use strict';

/*
 * Offline probe for Valve's public economy_common.js inversion paths.
 * The input file must already have been fetched separately; this script performs
 * no network access and uses only synthetic integer minor-unit totals. Positive
 * fee caps are synthetic fixtures and do not represent real provider cap values.
 */

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const vm = require('vm');
const { Worker, isMainThread, parentPort, workerData } = require('worker_threads');

const expectedSha256 = '34dc3c7105886e81679ec7d32b75b2536ead2cb2b21c64021f9c6f254e9be360';

function verifySource(bytes) {
  const digest = crypto.createHash('sha256').update(bytes).digest('hex');
  if (digest !== expectedSha256) throw new Error('SHA-256 mismatch for pinned economy_common.js');
}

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

function createContext(source, sourcePath) {
  verifySource(source);
  const context = {};
  vm.createContext(context);
  vm.runInContext(Buffer.from(source).toString('utf8'), context, { filename: sourcePath, timeout: 5000 });
  return context;
}

function forward(context, base, publisherFee, platformFee, rgWallet) {
  return context.GetPurchasePrice(base, publisherFee, platformFee, rgWallet);
}

function branchName(publisherCapped, platformCapped) {
  if (publisherCapped && platformCapped) return 'both_capped';
  if (publisherCapped) return 'publisher_only';
  if (platformCapped) return 'platform_only';
  return 'uncapped';
}

function prepareInputs(increment, publisherCap, platformCap) {
  const rgWallet = wallet(increment);
  const { publisherFee, platformFee } = fees(publisherCap, platformCap);
  return {
    publisherFee,
    platformFee,
    rgWallet,
    nIncrement: parseInt(rgWallet['wallet_currency_increment'] ?? 1),
    nFloor: parseInt(rgWallet['wallet_market_minimum'] ?? 1),
    fPubRate: parseFloat(publisherFee.fee_rate),
    nPubCap: parseInt(publisherFee.fee_cap),
    fPlatformRate: parseFloat(platformFee.fee_rate),
    nPlatformCap: parseInt(platformFee.fee_cap),
  };
}

// Instrumented copy of GetListingPriceFromTotal. Every candidate is compared
// with the actual public function below; the copy exists only to expose
// termination, initial branch, and correction-step counts. Read-only wallet/fee
// inputs and their parsed scalar values are prepared once per scenario instead
// of being reallocated and reparsed for every total.
function instrumentedInverse(context, total, prepared) {
  const {
    publisherFee,
    platformFee,
    rgWallet,
    nIncrement,
    nFloor,
    fPubRate,
    nPubCap,
    fPlatformRate,
    nPlatformCap,
  } = prepared;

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
    forward: forward(context, candidate, publisherFee, platformFee, rgWallet),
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

function canonicalBaseValues(increment, maxTotal) {
  const values = [marketMinimum];
  for (let base = increment; base <= maxTotal; base += increment) values.push(base);
  return values;
}

function arbitraryPositiveBaseValues(maxTotal) {
  return Array.from({ length: maxTotal - marketMinimum + 1 }, (_, index) => index + marketMinimum);
}

function forwardReachability(context, baseValues, prepared) {
  const { publisherFee, platformFee, rgWallet } = prepared;
  const byTotal = new Map();
  for (const base of baseValues) {
    const total = forward(context, base, publisherFee, platformFee, rgWallet);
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

function positiveBaseExample(total, increment, publisherCap, platformCap, canonical, arbitrary, probe) {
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

function evaluateIncrement(context, increment) {
  const scenarioResults = [];
  const positiveBaseExamples = [];
  const examples = {};
  const namedExamples = [];
  const stepDistribution = {};
  let instrumentedCandidateMismatches = 0;
  let firstMismatch = null;

  for (const scenario of capScenarios(increment)) {
    const scenarioCounts = emptyCounts();
    const scenarioBranches = emptyBranchCounts();
    const { publisherFee, platformFee } = fees(scenario.publisherCap, scenario.platformCap);
    const rgWallet = wallet(increment);
    const prepared = prepareInputs(increment, scenario.publisherCap, scenario.platformCap);

    const canonical = forwardReachability(context, canonicalBaseValues(increment, totalHi), prepared);
    const arbitrary = forwardReachability(context, arbitraryPositiveBaseValues(totalHi), prepared);
    const reachability = compareReachabilityModels(canonical, arbitrary);

    for (let total = totalLo; total <= totalHi; total++) {
      const actual = context.GetListingPriceFromTotal(
        total,
        publisherFee,
        platformFee,
        rgWallet,
      );
      const probe = { total, ...instrumentedInverse(context, total, prepared) };
      if (increment === 2 && scenario.platformCap === 0 && (
          (scenario.publisherCap === 0 && (total === 5 || total === 22))
          || (scenario.publisherCap === 1 && total === 42))) {
        positiveBaseExamples.push(positiveBaseExample(
          total, increment, scenario.publisherCap, scenario.platformCap, canonical, arbitrary, probe,
        ));
      }
      if (actual !== probe.candidate) {
        instrumentedCandidateMismatches += 1;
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
      scenarioBranches[probe.initialBranch] += 1;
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
    scenarioResults.push({
      key: `${increment}:${scenario.name}`,
      scenarioName: scenario.name,
      counts: {
        positive_base_reachability: reachability,
        ...scenarioCounts,
        initial_branches: scenarioBranches,
      },
      branches: scenarioBranches,
    });
  }

  return {
    increment,
    scenarioResults,
    positiveBaseExamples,
    examples,
    namedExamples,
    stepDistribution,
    instrumentedCandidateMismatches,
    firstMismatch,
  };
}

function evaluateIncrements(source, sourcePath, incrementList) {
  const context = createContext(source, sourcePath);
  return incrementList.map((increment) => evaluateIncrement(context, increment));
}

function addCounts(target, part) {
  for (const key of [
    'cases',
    'verified_exact',
    'verify_failed',
    'exact_terminations',
    'overshot_breaks',
    'loop_exhaustions',
    'noncanonical_exact_candidates',
  ]) {
    target[key] += part[key];
  }
  target.max_correction_steps = Math.max(target.max_correction_steps, part.max_correction_steps);
}

function mergeIncrementResults(source, incrementResults) {
  const byIncrement = new Map(incrementResults.map((result) => [result.increment, result]));
  const positiveBaseExamples = [];
  const reachability = emptyReachabilityCounts();
  reachability.base_input_cases = 0;
  const aggregate = emptyCounts();
  aggregate.instrumented_candidate_mismatches = 0;
  const branchAggregate = emptyBranchCounts();
  const stepDistribution = {};
  const examples = {};
  const namedExamples = [];
  const scenarioAggregates = {};
  let firstMismatch = null;

  for (const increment of increments) {
    const result = byIncrement.get(increment);
    if (!result) throw new Error('missing worker result for increment ' + increment);
    positiveBaseExamples.push(...result.positiveBaseExamples);
    aggregate.instrumented_candidate_mismatches += result.instrumentedCandidateMismatches;
    if (!firstMismatch && result.firstMismatch) firstMismatch = result.firstMismatch;
    for (const [termination, example] of Object.entries(result.examples)) {
      if (!examples[termination]) examples[termination] = example;
    }
    namedExamples.push(...result.namedExamples);
    for (const [steps, count] of Object.entries(result.stepDistribution)) {
      stepDistribution[steps] = (stepDistribution[steps] || 0) + count;
    }
    for (const scenarioResult of result.scenarioResults) {
      scenarioAggregates[scenarioResult.key] = scenarioResult.counts;
      addReachabilityCounts(reachability, scenarioResult.counts.positive_base_reachability,
        increment, scenarioResult.scenarioName);
      reachability.base_input_cases += totalHi - marketMinimum + 1;
      addCounts(aggregate, scenarioResult.counts);
      for (const branch of Object.keys(branchAggregate)) {
        branchAggregate[branch] += scenarioResult.branches[branch];
      }
    }
  }

  const selectedKeys = [];
  for (const increment of [2, 3, 10, 20, 39, 40, 100, 1000]) {
    for (const scenario of capScenarios(increment)) {
      selectedKeys.push(`${increment}:${scenario.name}`);
    }
  }

  return {
    source_sha256: crypto.createHash('sha256').update(source).digest('hex'),
    source_bytes: Buffer.byteLength(source),
    node_version: process.version,
    domain: {
      positive_base_inputs: [marketMinimum, totalHi],
      buyer_total_minor_units: [totalLo, totalHi],
      systematic_increments: [2, 101],
      oversize_increments: oversizeIncrements,
      market_minimum: marketMinimum,
      publisher_fee_rate: 0.10,
      platform_fee_rate: 0.05,
      cap_scenarios: capScenarios(2).map((scenario) => scenario.name),
      caps: 'synthetic positive fixtures plus uncapped control; no real provider values',
    },
    aggregate,
    positive_base_reachability: reachability,
    positive_base_named_examples: [22, 5, 42].map((total) => positiveBaseExamples.find((item) => item.total === total)),
    initial_branches: branchAggregate,
    step_distribution: stepDistribution,
    termination_examples: examples,
    named_examples: namedExamples,
    per_scenario_selected: Object.fromEntries(selectedKeys.map((key) => [key, scenarioAggregates[key]])),
    first_mismatch: firstMismatch,
  };
}

function resolveWorkerCount(taskCount) {
  return Math.max(1, Math.min(8, os.cpus().length || 1, taskCount));
}

function shardIncrements(incrementList, workerCount) {
  const shards = Array.from({ length: workerCount }, () => []);
  incrementList.forEach((increment, index) => {
    shards[index % workerCount].push(increment);
  });
  return shards.filter((shard) => shard.length > 0);
}

function runWorker(source, sourcePath, incrementList) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(__filename, {
      workerData: { source, sourcePath, increments: incrementList },
    });
    worker.once('message', resolve);
    worker.once('error', reject);
    worker.once('exit', (code) => {
      if (code !== 0) reject(new Error(`probe worker exited with code ${code}`));
    });
  });
}

async function evaluateAcrossWorkers(source, sourcePath, incrementList) {
  const workerCount = resolveWorkerCount(incrementList.length);
  if (workerCount === 1) {
    return evaluateIncrements(source, sourcePath, incrementList);
  }
  const shards = shardIncrements(incrementList, workerCount);
  const shardResults = await Promise.all(
    shards.map((shard) => runWorker(source, sourcePath, shard)),
  );
  return shardResults.flat();
}

async function main() {
  const sourcePath = process.argv[3];
  if (process.argv.length !== 4 || process.argv[2] !== '--exhaustive' || !sourcePath) {
    console.error('usage: node tools/valve_public_increment_probe.js --exhaustive /path/to/economy_common.js');
    process.exit(2);
  }

  const source = fs.readFileSync(sourcePath);
  try {
    verifySource(source);
  } catch (error) {
    console.error(error.message);
    process.exitCode = 2;
    return;
  }
  const incrementResults = await evaluateAcrossWorkers(source, sourcePath, increments);
  const result = mergeIncrementResults(source, incrementResults);
  console.log(JSON.stringify(result, null, 2));
  if (result.first_mismatch) process.exitCode = 1;
}

if (isMainThread) {
  main().catch((error) => {
    console.error(error);
    process.exit(1);
  });
} else {
  const results = evaluateIncrements(workerData.source, workerData.sourcePath, workerData.increments);
  parentPort.postMessage(results);
}
