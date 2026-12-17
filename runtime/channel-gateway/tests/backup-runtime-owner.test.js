'use strict';

/**
 * runtime/channel-gateway/tests/backup-runtime-owner.test.js
 *
 * Deterministic Unit & Integration Tests for BackupRuntimeOwner (TG-MVP-09 / T11-main).
 *
 * Invariants Verified:
 * 1. Default lifecycle contract: repository open -> scheduler start.
 * 2. Strict stop ordering: scheduler stop -> repository close.
 * 3. Consistent stateRoot propagation to repository & scheduler.
 * 4. Duplicate start fail closed.
 * 5. Safe idempotent stop (pre-start and repeated).
 * 6. Error handling: repository open failure leaves scheduler uninstantiated.
 * 7. Error handling: scheduler factory / start failure closes opened repository.
 * 8. Stop does not trigger backups.
 * 9. Structural source assertions: zero signal handlers, zero env/argv/config, zero child processes.
 * 10. Real integration with real SqliteStateRepository and temp directory.
 * 11. Real integration avoids duplicate backup when fresh canonical backup exists (injected clock: same-millisecond,
 *     24h threshold edges; never the wall clock).
 * 12. F4: schedulerOptions allowlist enforcement (repository, stateRoot, logger, unknown keys fail closed).
 * 13. F2: bounded non-secret diagnostic logging on stop failure (no raw Error, no path, no secret).
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');

const { BackupRuntimeOwner } = require('../core/backup-runtime-owner');
const { BACKUP_FRESHNESS_THRESHOLD_MS } = require('../core/backup-scheduler');
const { SqliteStateRepository } = require('../core/sqlite-state-repository');

const SYNTHETIC_STATE_ROOT =
  process.platform === 'win32'
    ? 'C:\\Synthetic\\Gateway\\RuntimeOwnerStateRoot'
    : '/synthetic/gateway/runtime-owner-state-root';

function createMockLifecycleTracker() {
  const events = [];

  const mockRepo = {
    isClosed: false,
    close() {
      this.isClosed = true;
      events.push('repository.close');
    },
    createVerifiedBackup() {
      events.push('repository.createVerifiedBackup');
      return { success: true };
    },
  };

  const mockScheduler = {
    isStarted: false,
    start() {
      this.isStarted = true;
      events.push('scheduler.start');
    },
    stop() {
      this.isStarted = false;
      events.push('scheduler.stop');
    },
  };

  return {
    events,
    mockRepo,
    mockScheduler,
  };
}

// ---------------------------------------------------------------------------
// Unit Tests
// ---------------------------------------------------------------------------

test('1. default responsibility contract: repository open -> scheduler start', () => {
  const tracker = createMockLifecycleTracker();
  let repoFactoryRoot = null;
  let schedulerFactoryRoot = null;

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: (root) => {
      repoFactoryRoot = root;
      tracker.events.push('repository.open');
      return tracker.mockRepo;
    },
    schedulerFactory: (repo, root) => {
      schedulerFactoryRoot = root;
      tracker.events.push('scheduler.create');
      return tracker.mockScheduler;
    },
  });

  owner.start();
  assert.equal(owner.isStarted, true);
  assert.deepEqual(tracker.events, [
    'repository.open',
    'scheduler.create',
    'scheduler.start',
  ]);
  assert.equal(repoFactoryRoot, SYNTHETIC_STATE_ROOT);
  assert.equal(schedulerFactoryRoot, SYNTHETIC_STATE_ROOT);
  owner.stop();
});

test('2. stop order: scheduler stop -> repository close', () => {
  const tracker = createMockLifecycleTracker();

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
  });

  owner.start();
  tracker.events.length = 0; // Clear start events

  owner.stop();
  assert.equal(owner.isStarted, false);
  assert.deepEqual(tracker.events, ['scheduler.stop', 'repository.close']);
  assert.equal(tracker.mockRepo.isClosed, true);
});

test('3. same stateRoot passed to repository and scheduler', () => {
  let passedToRepo = null;
  let passedToScheduler = null;

  const tracker = createMockLifecycleTracker();
  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: (root) => {
      passedToRepo = root;
      return tracker.mockRepo;
    },
    schedulerFactory: (repo, root) => {
      passedToScheduler = root;
      return tracker.mockScheduler;
    },
  });

  owner.start();
  assert.equal(passedToRepo, SYNTHETIC_STATE_ROOT);
  assert.equal(passedToScheduler, SYNTHETIC_STATE_ROOT);
  owner.stop();
});

test('4. duplicate start fail closed', () => {
  const tracker = createMockLifecycleTracker();
  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
  });

  owner.start();
  assert.throws(() => owner.start(), /already started/);
  owner.stop();
});

test('5. stop before start idempotent', () => {
  const tracker = createMockLifecycleTracker();
  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
  });

  // Calling stop before start is a safe no-op
  assert.doesNotThrow(() => owner.stop());
  assert.equal(tracker.events.length, 0);
  assert.equal(owner.isStarted, false);
});

test('6. stop repeated idempotent', () => {
  const tracker = createMockLifecycleTracker();
  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
  });

  owner.start();
  owner.stop();
  const stopEventCount = tracker.events.length;

  // Second stop should do nothing
  owner.stop();
  assert.equal(tracker.events.length, stopEventCount);
});

test('7. repository open failure: scheduler not created', () => {
  let schedulerFactoryCalled = false;

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => {
      throw new Error('Database locked / open failure');
    },
    schedulerFactory: () => {
      schedulerFactoryCalled = true;
      return {};
    },
  });

  assert.throws(() => owner.start(), /Database locked \/ open failure/);
  assert.equal(schedulerFactoryCalled, false);
  assert.equal(owner.isStarted, false);
});

test('8. scheduler factory failure: opened repository is closed', () => {
  const tracker = createMockLifecycleTracker();

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => {
      throw new Error('Scheduler instantiation error');
    },
  });

  assert.throws(() => owner.start(), /Scheduler instantiation error/);
  assert.equal(tracker.mockRepo.isClosed, true);
  assert.equal(owner.isStarted, false);
});

test('9. scheduler.start structural throw: repository is closed', () => {
  const tracker = createMockLifecycleTracker();
  tracker.mockScheduler.start = () => {
    throw new Error('Scheduler start crashed');
  };

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
  });

  assert.throws(() => owner.start(), /Scheduler start crashed/);
  assert.equal(tracker.mockRepo.isClosed, true);
  assert.equal(owner.isStarted, false);
});

test('10. owner stop does not trigger backup', () => {
  const tracker = createMockLifecycleTracker();
  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
  });

  owner.start();
  owner.stop();

  const backupCalls = tracker.events.filter((e) => e === 'repository.createVerifiedBackup');
  assert.equal(backupCalls.length, 0);
});

test('11. owner source does not install process.on / SIGINT / SIGTERM', () => {
  const sourcePath = path.join(__dirname, '../core/backup-runtime-owner.js');
  const source = fs.readFileSync(sourcePath, 'utf8');

  // Strip comments before checking for runtime invocations
  const stripped = source.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, '');
  assert.equal(stripped.includes('process.on'), false);
  assert.equal(stripped.includes('SIGINT'), false);
  assert.equal(stripped.includes('SIGTERM'), false);
});

test('12. owner does not read env / argv / Local Config', () => {
  const sourcePath = path.join(__dirname, '../core/backup-runtime-owner.js');
  const source = fs.readFileSync(sourcePath, 'utf8');
  const stripped = source.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, '');

  assert.equal(stripped.includes('process.env'), false);
  assert.equal(stripped.includes('process.argv'), false);
  assert.equal(stripped.includes('local-config-loader'), false);
  assert.equal(stripped.includes('loadDataLocationConfigFromFile'), false);
});

test('13. owner does not create child process / daemon', () => {
  const sourcePath = path.join(__dirname, '../core/backup-runtime-owner.js');
  const source = fs.readFileSync(sourcePath, 'utf8');
  const stripped = source.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, '');

  assert.equal(stripped.includes('child_process'), false);
  assert.equal(stripped.includes('fork'), false);
  assert.equal(stripped.includes('spawn'), false);
  assert.equal(stripped.includes('daemon'), false);
});

// ---------------------------------------------------------------------------
// Real Integration Tests with Real SqliteStateRepository in Repo Temp Dir
// ---------------------------------------------------------------------------

test('14. real integration test: no prior backup -> exactly one verified backup artifact created on startup; repo closed on stop', () => {
  const tempDir = path.join(
    __dirname,
    'temp-integration-owner-' + Date.now() + '-' + Math.floor(Math.random() * 10000)
  );
  fs.mkdirSync(tempDir, { recursive: true });

  const owner = new BackupRuntimeOwner({
    stateRoot: tempDir,
  });

  try {
    owner.start();
    assert.equal(owner.isStarted, true);
    assert.ok(owner.repository instanceof SqliteStateRepository);

    // Check directory contents: backups must be in stateRoot/backups/
    const backupDir = path.join(tempDir, 'backups');
    assert.equal(fs.existsSync(backupDir), true);
    const files = fs.readdirSync(backupDir);
    const backupFiles = files.filter(
      (f) => f.startsWith('channel-gateway-state.backup-') && f.endsWith('.sqlite3')
    );

    // Exactly one verified backup artifact created
    assert.equal(backupFiles.length, 1);

    const backupPath = path.join(backupDir, backupFiles[0]);
    const stat = fs.lstatSync(backupPath);
    assert.equal(stat.isFile(), true);
    assert.equal(stat.isSymbolicLink(), false);

    // Root-level of stateRoot must have 0 backups
    const rootFiles = fs.readdirSync(tempDir).filter(
      (f) => f.startsWith('channel-gateway-state.backup-') && f.endsWith('.sqlite3')
    );
    assert.equal(rootFiles.length, 0);

    const repoRef = owner.repository;
    owner.stop();
    assert.equal(owner.isStarted, false);
    assert.equal(owner.repository, null);

    // Verify repository was closed
    assert.throws(
      () => repoRef.createVerifiedBackup(),
      /Repository is closed/
    );
  } finally {
    try {
      owner.stop();
    } catch (_) {}
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

// Freshness scenarios use an injected clock (schedulerOptions.now), never the wall clock.
// File mtimes carry sub-millisecond precision while Date.now() is whole milliseconds, and the two clocks are not
// guaranteed to agree to the millisecond on every platform. Comparing a just-written backup against a live
// Date.now() made test 15 fail intermittently on Windows (B117-G7B3B2-ONE-LINER-R2-261119 S1: 2 !== 1), so the
// second owner's now() is derived from the first backup's own mtime instead, rounded UP to a whole millisecond so
// that now() is never earlier than the mtime. Same-millisecond floor (now = floor(mtime)) was fixed by TD-095
// (g6-clock-1) via Math.floor(mtimeMs) > nowMs and Math.min(latestBackupMtimeMs, nowMs); see tests 15d and 15e.
function runFreshnessScenario(tempPrefix, nowOffsetMs) {
  const tempDir = path.join(
    __dirname,
    tempPrefix + Date.now() + '-' + Math.floor(Math.random() * 10000)
  );
  fs.mkdirSync(tempDir, { recursive: true });

  const owner1 = new BackupRuntimeOwner({ stateRoot: tempDir });
  let owner2 = null;

  try {
    // 1. First owner run creates the initial backup
    owner1.start();
    owner1.stop();

    const backupDir = path.join(tempDir, 'backups');
    const isBackup = (f) => f.startsWith('channel-gateway-state.backup-') && f.endsWith('.sqlite3');
    const backupFilesFirst = fs.readdirSync(backupDir).filter(isBackup);
    assert.equal(backupFilesFirst.length, 1);

    // 2. Second owner run on the same stateRoot, clock fixed relative to the first backup's mtime
    const firstMtimeMs = fs.lstatSync(path.join(backupDir, backupFilesFirst[0])).mtimeMs;
    const injectedNowMs = Math.ceil(firstMtimeMs) + nowOffsetMs;
    owner2 = new BackupRuntimeOwner({
      stateRoot: tempDir,
      schedulerOptions: { now: () => injectedNowMs },
    });
    owner2.start();
    owner2.stop();

    return fs.readdirSync(backupDir).filter(isBackup).length;
  } finally {
    try {
      owner1.stop();
    } catch (_) {}
    try {
      if (owner2 !== null) {
        owner2.stop();
      }
    } catch (_) {}
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
}

test('15. real integration test: with existing fresh backup (<24h), owner startup does not create a second backup', () => {
  // Injected clock 1 second after the first backup: fresh by any reading of the policy.
  assert.equal(runFreshnessScenario('temp-integration-fresh-', 1000), 1);
});

test('15a. injected clock at the first backup mtime rounded up to a whole millisecond (now not earlier than mtime): owner startup does not create a second backup', () => {
  // Boundary: now() equals the new backup's mtime rounded up, so now() is never earlier than the mtime.
  // Note: the now = floor(mtime) sub-millisecond case (TD-095 / g6-clock-1) is fixed in production
  // and explicitly verified by real integration tests 15d and 15e.
  assert.equal(runFreshnessScenario('temp-integration-fresh-same-ms-', 0), 1);
});

test('15b. injected clock one millisecond before the 24h threshold: backup is still fresh, no second backup', () => {
  assert.equal(runFreshnessScenario('temp-integration-fresh-edge-', BACKUP_FRESHNESS_THRESHOLD_MS - 1), 1);
});

test('15c. injected clock one millisecond past the 24h threshold: backup is stale, exactly one new backup is created', () => {
  assert.equal(runFreshnessScenario('temp-integration-stale-edge-', BACKUP_FRESHNESS_THRESHOLD_MS + 1), 2);
});

test('15d. TD-095 / S1C-021 real integration test: injected clock at floor(firstMtimeMs) (raw disk and deterministic +0.625ms lstatSync) does not create a second backup and keeps lastSuccessAt <= updatedAt', () => {
  const tempDir = fs.mkdtempSync(path.join(__dirname, 'temp-integration-same-ms-floor-'));
  let owner1 = null;
  let owner2 = null;
  let owner3 = null;

  try {
    owner1 = new BackupRuntimeOwner({ stateRoot: tempDir });
    owner1.start();
    owner1.stop();

    const backupDir = path.join(tempDir, 'backups');
    const isBackup = (f) => f.startsWith('channel-gateway-state.backup-') && f.endsWith('.sqlite3');
    const firstBackups = fs.readdirSync(backupDir).filter(isBackup);
    assert.equal(firstBackups.length, 1);

    const firstMtimeMs = fs.lstatSync(path.join(backupDir, firstBackups[0])).mtimeMs;
    const floorNowMs = Math.floor(firstMtimeMs);

    // Sub-case 1: raw disk stat with now = Math.floor(firstMtimeMs)
    owner2 = new BackupRuntimeOwner({
      stateRoot: tempDir,
      schedulerOptions: { now: () => floorNowMs },
    });
    owner2.start();
    owner2.stop();

    assert.equal(fs.readdirSync(backupDir).filter(isBackup).length, 1);
    const healthRaw = JSON.parse(fs.readFileSync(path.join(tempDir, 'backup-health.json'), 'utf8'));
    assert.equal(healthRaw.state, 'OK');
    assert.equal(healthRaw.reasonCodes.includes('NO_SUCCESSFUL_BACKUP_48H'), false);
    assert.equal(healthRaw.lastSuccessAt, floorNowMs);
    assert.equal(healthRaw.updatedAt, floorNowMs);
    assert.ok(healthRaw.lastSuccessAt <= healthRaw.updatedAt);

    // Sub-case 2: deterministic +0.625ms sub-millisecond lstatSync wrapper with now = floorNowMs
    const wrappedFs = new Proxy(fs, {
      get(target, prop) {
        if (prop === 'lstatSync') {
          return (...args) => {
            const st = target.lstatSync(...args);
            const p = args[0];
            if (typeof p === 'string' && isBackup(path.basename(p))) {
              return new Proxy(st, {
                get(sTarget, sProp) {
                  if (sProp === 'mtimeMs') return floorNowMs + 0.625;
                  if (sProp === 'mtime') return new Date(floorNowMs);
                  const sv = sTarget[sProp];
                  return typeof sv === 'function' ? sv.bind(sTarget) : sv;
                },
              });
            }
            return st;
          };
        }
        const v = target[prop];
        return typeof v === 'function' ? v.bind(target) : v;
      },
    });

    owner3 = new BackupRuntimeOwner({
      stateRoot: tempDir,
      schedulerOptions: { now: () => floorNowMs, fs: wrappedFs },
    });
    owner3.start();
    owner3.stop();

    assert.equal(fs.readdirSync(backupDir).filter(isBackup).length, 1);
    const healthFrac = JSON.parse(fs.readFileSync(path.join(tempDir, 'backup-health.json'), 'utf8'));
    assert.equal(healthFrac.state, 'OK');
    assert.equal(healthFrac.reasonCodes.includes('NO_SUCCESSFUL_BACKUP_48H'), false);
    assert.equal(healthFrac.lastSuccessAt, floorNowMs);
    assert.equal(healthFrac.updatedAt, floorNowMs);
    assert.ok(healthFrac.lastSuccessAt <= healthFrac.updatedAt);
  } finally {
    try {
      if (owner1 !== null) owner1.stop();
    } catch (_) {}
    try {
      if (owner2 !== null) owner2.stop();
    } catch (_) {}
    try {
      if (owner3 !== null) owner3.stop();
    } catch (_) {}
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test('15e. TD-095 / S1C-021 real integration test: injected clock 1ms before floor(firstMtimeMs) treats backup as future and creates a second backup', () => {
  const tempDir = fs.mkdtempSync(path.join(__dirname, 'temp-integration-future-1ms-'));
  let owner1 = null;
  let owner2 = null;

  try {
    owner1 = new BackupRuntimeOwner({ stateRoot: tempDir });
    owner1.start();
    owner1.stop();

    const backupDir = path.join(tempDir, 'backups');
    const isBackup = (f) => f.startsWith('channel-gateway-state.backup-') && f.endsWith('.sqlite3');
    const firstBackups = fs.readdirSync(backupDir).filter(isBackup);
    assert.equal(firstBackups.length, 1);

    const firstMtimeMs = fs.lstatSync(path.join(backupDir, firstBackups[0])).mtimeMs;
    const futureNowMs = Math.floor(firstMtimeMs) - 1;

    owner2 = new BackupRuntimeOwner({
      stateRoot: tempDir,
      schedulerOptions: { now: () => futureNowMs },
    });
    owner2.start();
    owner2.stop();

    assert.equal(fs.readdirSync(backupDir).filter(isBackup).length, 2);
  } finally {
    try {
      if (owner1 !== null) owner1.stop();
    } catch (_) {}
    try {
      if (owner2 !== null) owner2.stop();
    } catch (_) {}
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// F4 & F2 Tests
// ---------------------------------------------------------------------------

test('16. F4: schedulerOptions.repository in constructor throws TypeError', () => {
  assert.throws(
    () =>
      new BackupRuntimeOwner({
        stateRoot: SYNTHETIC_STATE_ROOT,
        schedulerOptions: { repository: {} },
      }),
    /contains forbidden or unknown key: 'repository'/
  );
});

test('17. F4: schedulerOptions.stateRoot in constructor throws TypeError', () => {
  assert.throws(
    () =>
      new BackupRuntimeOwner({
        stateRoot: SYNTHETIC_STATE_ROOT,
        schedulerOptions: { stateRoot: '/other/path' },
      }),
    /contains forbidden or unknown key: 'stateRoot'/
  );
});

test('18. F4: schedulerOptions.logger in constructor throws TypeError', () => {
  assert.throws(
    () =>
      new BackupRuntimeOwner({
        stateRoot: SYNTHETIC_STATE_ROOT,
        schedulerOptions: { logger: {} },
      }),
    /contains forbidden or unknown key: 'logger'/
  );
});

test('19. F4: unknown key in schedulerOptions throws TypeError', () => {
  assert.throws(
    () =>
      new BackupRuntimeOwner({
        stateRoot: SYNTHETIC_STATE_ROOT,
        schedulerOptions: { arbitraryKey: true },
      }),
    /contains forbidden or unknown key: 'arbitraryKey'/
  );
  assert.throws(
    () =>
      new BackupRuntimeOwner({
        stateRoot: SYNTHETIC_STATE_ROOT,
        schedulerOptions: { backupIntervalMs: 1000 },
      }),
    /contains forbidden or unknown key: 'backupIntervalMs'/
  );
});

test('20. F4: allowed schedulerOptions (now, setIntervalFn, clearIntervalFn, fs) forwarded; canonical identity preserved', () => {
  const customNow = () => 12345;
  const customSetInterval = () => 1;
  const customClearInterval = () => {};
  const customFs = {};
  let receivedOpts = null;

  const tracker = createMockLifecycleTracker();
  const customLogger = { error: () => {}, warn: () => {} };

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    logger: customLogger,
    schedulerOptions: {
      now: customNow,
      setIntervalFn: customSetInterval,
      clearIntervalFn: customClearInterval,
      fs: customFs,
    },
    schedulerFactory: (repo, root, opts) => {
      receivedOpts = opts;
      return tracker.mockScheduler;
    },
  });

  owner.start();
  assert.equal(receivedOpts.now, customNow);
  assert.equal(receivedOpts.setIntervalFn, customSetInterval);
  assert.equal(receivedOpts.clearIntervalFn, customClearInterval);
  assert.equal(receivedOpts.fs, customFs);
  assert.equal(receivedOpts.repository, tracker.mockRepo);
  assert.equal(receivedOpts.stateRoot, SYNTHETIC_STATE_ROOT);
  assert.equal(receivedOpts.logger, customLogger);
  owner.stop();
});

test('21. F2: scheduler.stop failure logs bounded non-secret diagnostic without raw Error/path/secret', () => {
  const tracker = createMockLifecycleTracker();
  const loggedErrors = [];
  const customLogger = {
    error: (msg, ...args) => {
      loggedErrors.push({ msg, args });
    },
  };

  const sensitiveErr = new Error(
    'Failed to stop scheduler at /var/run/secret/path?token=ghp_secretTokenValue123'
  );
  sensitiveErr.code = 'STOP_SCHED_ERR';

  tracker.mockScheduler.stop = () => {
    throw sensitiveErr;
  };

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
    logger: customLogger,
  });

  owner.start();
  owner.stop();

  assert.equal(loggedErrors.length, 1);
  const { msg, args } = loggedErrors[0];
  assert.equal(args.length, 0, 'Must NOT pass raw Error object as second argument');
  assert.equal(typeof msg, 'string');
  assert.match(msg, /\[BackupRuntimeOwner\] StopScheduler: name=Error, code=STOP_SCHED_ERR/);
  assert.equal(msg.includes('/var/run/secret/path'), false, 'Path must not be logged');
  assert.equal(msg.includes('ghp_secretTokenValue123'), false, 'Secret must not be logged');
  assert.equal(msg.includes('Failed to stop scheduler'), false, 'Raw message must not be logged');
});

test('22. F2: repository.close failure logs bounded non-secret diagnostic without raw Error/path/secret', () => {
  const tracker = createMockLifecycleTracker();
  const loggedErrors = [];
  const customLogger = {
    error: (msg, ...args) => {
      loggedErrors.push({ msg, args });
    },
  };

  const sensitiveErr = new Error(
    'Failed to close repo at C:\\Sensitive\\StateRoot\\db.sqlite3 with password=MySecret123'
  );
  sensitiveErr.code = 'CLOSE_REPO_FAIL';

  tracker.mockRepo.close = () => {
    throw sensitiveErr;
  };

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: () => tracker.mockScheduler,
    logger: customLogger,
  });

  owner.start();
  owner.stop();

  assert.equal(loggedErrors.length, 1);
  const { msg, args } = loggedErrors[0];
  assert.equal(args.length, 0, 'Must NOT pass raw Error object as second argument');
  assert.equal(typeof msg, 'string');
  assert.match(msg, /\[BackupRuntimeOwner\] CloseRepository: name=Error, code=CLOSE_REPO_FAIL/);
  assert.equal(msg.includes('C:\\Sensitive\\StateRoot'), false, 'Path must not be logged');
  assert.equal(msg.includes('MySecret123'), false, 'Secret must not be logged');
  assert.equal(msg.includes('Failed to close repo'), false, 'Raw message must not be logged');
});

test('23. TG-MVP-09A: top-level backupPolicy forwarded to scheduler factory, immutable override guarded', () => {
  const tracker = createMockLifecycleTracker();
  let passedOpts = null;
  const policy = { maxTotalBytes: 500_000_000, minKeepCount: 5 };

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: (repo, root, opts) => {
      passedOpts = opts;
      return tracker.mockScheduler;
    },
    backupPolicy: policy,
  });

  assert.deepEqual(owner.backupPolicy, policy);
  owner.start();
  owner.stop();

  assert.ok(passedOpts);
  assert.deepEqual(passedOpts.backupPolicy, policy);
});

test('24. TG-MVP-09A: schedulerOptions.backupPolicy forbidden fail-closed', () => {
  assert.throws(
    () =>
      new BackupRuntimeOwner({
        stateRoot: SYNTHETIC_STATE_ROOT,
        schedulerOptions: { backupPolicy: { maxTotalBytes: 100 } },
      }),
    /schedulerOptions contains forbidden or unknown key: 'backupPolicy'/
  );
});

test('25. TG-MVP-09A: statfsSync permitted in schedulerOptions and forwarded to scheduler', () => {
  const tracker = createMockLifecycleTracker();
  let passedOpts = null;
  const fakeStatfs = () => ({ bavail: 1000, bsize: 4096 });

  const owner = new BackupRuntimeOwner({
    stateRoot: SYNTHETIC_STATE_ROOT,
    repositoryFactory: () => tracker.mockRepo,
    schedulerFactory: (repo, root, opts) => {
      passedOpts = opts;
      return tracker.mockScheduler;
    },
    schedulerOptions: { statfsSync: fakeStatfs },
  });

  owner.start();
  owner.stop();

  assert.ok(passedOpts);
  assert.equal(passedOpts.statfsSync, fakeStatfs);
});
