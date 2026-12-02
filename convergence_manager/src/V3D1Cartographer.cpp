#include "Files.hpp"
#include "V3D1Config.hpp"
#include "V3D1PrivateOutput.hpp"
#include "V3D1Reports.hpp"
#include "V3Pose.hpp"

#include <QCommandLineParser>
#include <QCoreApplication>
#include <QDateTime>
#include <QDirIterator>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QLockFile>
#include <QProcess>
#include <QTemporaryDir>
#include <QTextStream>
#include <cmath>
#include <filesystem>
#include <limits>

#ifdef Q_OS_WIN
#include <qt_windows.h>
#elif defined(Q_OS_LINUX)
#include <fcntl.h>
#include <linux/fs.h>
#include <sys/syscall.h>
#include <unistd.h>
#endif

namespace d1 {
namespace {

using convergence::digest;
using convergence::fileDigest;
using convergence::identifier;
using convergence::parseUniqueObject;
using convergence::read;
using convergence::relative;
using convergence::require;
using convergence::write;

const QString receiptSchema = "v3.d1.experimental_receipt/1";
const QString operation = "CREATE_SUPPORT";
const QString target = "anchor:iso-carrier";
const QString sourceRoot = "hardware/mecanique/cartographe/assemblages/Prototype_Cartographe.FCStd";
const QString sourceSha = "87eec08311e206cdaadb85911afd2aec0cf5386ee206b764a1749016e2cfecaa";
const QString handoffSha = "cfd625062f06f6c2f9d171f93d89c1c173f369fbba4ca2638b226497735102e0";
const QString closureSha = "6a0c01c8c225f1941b966a79cfedc6926af36c1522f6eb5ae42e74b65800e40c";

bool redirected(const QFileInfo &info)
{
#ifdef Q_OS_WIN
    const auto path = QDir::toNativeSeparators(info.absoluteFilePath()).toStdWString();
    const auto attrs = GetFileAttributesW(path.c_str());
    if (attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_REPARSE_POINT))
        return true;
#endif
    return info.isSymLink() || info.isJunction();
}

QString canonicalInput(const QString &input)
{
    const auto name = QDir::fromNativeSeparators(input);
    require(!name.isEmpty() && QDir::cleanPath(name) == name && !name.startsWith("//"),
            "D1_NON_CANONICAL_PATH: " + input);
    return QFileInfo(name).absoluteFilePath();
}

void checkPath(const QDir &root, const QString &path)
{
    auto current = root.absolutePath();
    for (const auto &part : relative(root, path).split('/')) {
        require(!part.contains(':') && !part.contains('\\') && !part.endsWith('.') && !part.endsWith(' '),
                "D1_NON_CANONICAL_PATH: " + path);
        current += '/' + part;
        const QFileInfo info(current);
        require(!redirected(info) && (!info.exists() || info.canonicalFilePath() == current),
                "D1_REDIRECTED_PATH: " + current);
    }
}

QString checkedFile(const QDir &root, const QString &path)
{
    checkPath(root, path);
    const QFileInfo info(path);
    require(info.isFile() && std::filesystem::hard_link_count(info.filesystemFilePath()) == 1,
            "D1_MISSING_OR_SHARED_FILE: " + path);
    return path;
}

void checkedDirectory(const QDir &root, const QString &path)
{
    checkPath(root, path);
    require(QFileInfo(path).isDir(), "D1_MISSING_DIRECTORY: " + path);
}

QJsonObject sealedJson(const QDir &root, const QString &path, const QString &sha)
{
    const auto bytes = read(checkedFile(root, path));
    require(digest(bytes) == sha, "D1_SEAL_MISMATCH: " + path);
    return parseUniqueObject(bytes, path);
}

QString safelyRelative(const QString &name)
{
    require(!name.isEmpty() && QDir::isRelativePath(name) && QDir::cleanPath(name) == name &&
                name.startsWith("hardware/mecanique/cartographe/"),
            "D1_INVALID_CLOSURE_PATH: " + name);
    return name;
}

struct Snapshot {
    QDir run, copy;
    QString occurrences, definitions, occurrencesSha, definitionsSha;
    QJsonObject files, natives;

    void verifyInventories() const
    {
        require(fileDigest(checkedFile(run, occurrences)) == occurrencesSha &&
                fileDigest(checkedFile(run, definitions)) == definitionsSha,
                "D1_INVENTORY_SEAL_MISMATCH");
        require(fileDigest(checkedFile(run, run.filePath("D0-HANDOFF.json"))) == handoffSha,
                "D1_HANDOFF_SEAL_MISMATCH");
    }
};

Snapshot snapshotAt(const QString &runPath, const QDir &workspace, const QDir &runtime)
{
    const auto candidateArea = runtime.filePath("d1-candidates");
    require(runPath != candidateArea && !runPath.startsWith(candidateArea + '/'),
            "D1_SOURCE_FROM_CANDIDATES_FORBIDDEN");
    checkedDirectory(runtime, runPath);
    checkedDirectory(runtime, runPath + "/copy");
    const QDir run(runPath);
    const QDir publicD0(QString::fromUtf8(config::checkout) + "/docs/verification/v3/d0");
    const auto handoff = sealedJson(run, run.filePath("D0-HANDOFF.json"), handoffSha);
    require(fileDigest(checkedFile(workspace, publicD0.filePath("D0-HANDOFF.json"))) == handoffSha,
            "D1_PUBLIC_HANDOFF_SEAL_MISMATCH");
    const auto closure = sealedJson(workspace, publicD0.filePath("source_closure.json"), closureSha);
    const auto source = handoff.value("source").toObject();
    require(handoff.value("schema") == "v3.d0.handoff/1" &&
            handoff.value("verdict") == "V3_D0_BASELINE_GO" &&
            handoff.value("physical_admission") == "DENY" &&
            handoff.value("cartographer_reference_mutation") == "DENY" &&
            source.value("root") == sourceRoot && source.value("root_sha256") == sourceSha &&
            source.value("closure").toObject().value("sha256") == closureSha &&
            closure.value("status") == "PASS" && closure.value("root") == sourceRoot &&
            closure.value("staging_check").toObject().value("status") == "PASS" &&
            closure.value("xlinks").toArray().size() == 375, "D1_D0_NOT_ADMITTED");

    const auto inventory = handoff.value("inventory").toObject();
    const auto occurrenceSpec = inventory.value("full").toObject();
    const auto definitionSpec = inventory.value("definitions").toObject();
    Snapshot snapshot{run, QDir(run.filePath("copy")),
                      run.filePath(QFileInfo(occurrenceSpec.value("path").toString()).fileName()),
                      run.filePath(QFileInfo(definitionSpec.value("path").toString()).fileName()),
                      occurrenceSpec.value("sha256").toString(), definitionSpec.value("sha256").toString(),
                      {}, {}};
    for (const auto &value : closure.value("files").toArray()) {
        const auto row = value.toObject();
        const auto path = safelyRelative(row.value("path").toString());
        const auto hash = row.value("copy_sha256").toString();
        require(row.value("status") == "FOUND" && !snapshot.files.contains(path) &&
                hash.size() == 64 && hash == row.value("source_sha256"),
                "D1_INVALID_CLOSURE_FILE: " + path);
        snapshot.files.insert(path, hash);
        if (row.value("native_closure").toBool())
            snapshot.natives.insert(path, hash);
    }
    require(snapshot.files.size() == 150 && snapshot.natives.size() == 137 &&
            snapshot.natives.value(sourceRoot) == sourceSha, "D1_INVALID_CLOSURE_COUNTS");
    snapshot.verifyInventories();
    return snapshot;
}

QString verifyTree(const QDir &root, const QJsonObject &expected, bool candidate = false)
{
    QSet<QString> directories;
    for (auto item = expected.begin(); item != expected.end(); ++item) {
        auto parent = QFileInfo(item.key()).path();
        while (parent != ".") {
            directories.insert(parent);
            parent = QFileInfo(parent).path();
        }
    }
    qsizetype count = 0;
    QString measuredRoot;
    constexpr auto filters = QDir::AllEntries | QDir::Hidden | QDir::System | QDir::NoDotAndDotDot;
    QStringList pending{root.absolutePath()};
    while (!pending.isEmpty()) {
        const auto directory = pending.takeLast();
        QDirIterator children(directory, filters);
        while (children.hasNext()) {
            const auto path = children.next();
            const auto name = relative(root, path);
            checkPath(root, path);
            if (children.fileInfo().isDir()) {
                require(directories.remove(name), "D1_UNSEALED_DIRECTORY: " + name);
                pending.append(path);
                continue;
            }
            require(expected.contains(name), "D1_UNSEALED_FILE: " + name);
            const auto measured = fileDigest(checkedFile(root, path));
            if (name == sourceRoot)
                measuredRoot = measured;
            if (!(candidate && name == sourceRoot))
                require(measured == expected.value(name), "D1_SOURCE_CHANGED: " + name);
            ++count;
        }
    }
    require(count == expected.size() && directories.isEmpty(), "D1_MISSING_CLOSURE_FILE");
    require(!candidate || measuredRoot != sourceSha, "D1_NO_NATIVE_FILE_CHANGE");
    return measuredRoot;
}

void cloneSnapshot(const Snapshot &snapshot, const QDir &stage)
{
    for (auto item = snapshot.files.begin(); item != snapshot.files.end(); ++item) {
        const auto name = item.key();
        const auto bytes = read(checkedFile(snapshot.copy, snapshot.copy.filePath(name)));
        require(digest(bytes) == item.value(), "D1_SOURCE_CHANGED_DURING_COPY: " + name);
        const auto destination = stage.filePath(name);
        const auto parent = QFileInfo(destination).absolutePath();
        checkPath(stage, parent);
        require(stage.mkpath(parent), "D1_COPY_DIRECTORY_FAILED: " + name);
        checkPath(stage, destination);
        QFile output(destination);
        require(output.open(QIODevice::WriteOnly | QIODevice::NewOnly) &&
                output.write(bytes) == bytes.size() && output.flush(), "D1_COPY_FAILED: " + name);
    }
    verifyTree(stage, snapshot.files);
}

QString readProvider()
{
    const QString configured = QString::fromUtf8(config::freecadPython);
    require(!configured.isEmpty(), "D1_PROVIDER_MISSING: interpréteur FreeCAD non provisionné");
    const auto executable = canonicalInput(configured);
    const QFileInfo info(executable);
    require(info.isExecutable() && info.isFile() && !redirected(info) &&
            info.canonicalFilePath() == executable,
            "D1_PROVIDER_MISSING: interpréteur FreeCAD indisponible");
    return executable;
}

QString workerPath()
{
    return QString::fromUtf8(config::checkout) + "/convergence_manager/native/v3_d1_cartographer.py";
}

QJsonObject runWorker(const QDir &trial, const QDir &copy, const QString &provider, const QString &phase)
{
    const auto report = trial.filePath(phase + ".json");
    QProcess process;
    process.setWorkingDirectory(trial.path());
    auto environment = QProcessEnvironment::systemEnvironment();
    for (const auto &key : environment.keys()) {
        const auto name = key.toUpper();
        if (name.startsWith("PYTHON") || name.startsWith("QT_") || name.startsWith("FREECAD") ||
            name.startsWith("LD_") || name.startsWith("DYLD_"))
            environment.remove(key);
    }
    environment.insert("QT_QPA_PLATFORM", "offscreen");
    environment.insert("TMP", trial.path());
    environment.insert("TEMP", trial.path());
    environment.insert("TMPDIR", trial.path());
    process.setProcessEnvironment(environment);
    process.setStandardOutputFile(trial.filePath(phase + ".stdout.log"));
    process.setStandardErrorFile(trial.filePath(phase + ".stderr.log"));
    process.start(provider, {"-I", "-B", "-X", "utf8", workerPath(), phase, copy.path(),
                             trial.filePath("job.json"), report});
    require(process.waitForStarted(5000), "D1_PROVIDER_START_FAILED: " + phase);
    const auto pid = process.processId();
    if (process.state() != QProcess::NotRunning && !process.waitForFinished(600000)) {
        process.kill();
        process.waitForFinished(5000);
        require(false, "D1_PROVIDER_TIMEOUT: " + phase);
    }
    require(process.exitStatus() == QProcess::NormalExit, "D1_PROVIDER_CRASH: " + phase);
    require(QFileInfo::exists(report), "D1_NATIVE_REPORT_MISSING: " + phase);
    const auto result = parseUniqueObject(read(checkedFile(trial, report)), report);
    require(process.exitCode() == 0 && result.value("status") == "PASS",
            "D1_NATIVE_REFUSAL: " + phase + " " + result.value("reason").toString());
    require(result.value("pid").toInteger() == pid, "D1_PROCESS_ID_MISMATCH: " + phase);
    return result;
}

QJsonObject nativeTrial(const QDir &pending, const QString &trialName, const QString &provider,
                        const Snapshot &snapshot, QJsonObject job, const QByteArray &mapping,
                        const QByteArray &domain)
{
    const auto trialPath = pending.filePath(trialName);
    require(pending.mkdir(trialName), "D1_TRIAL_DIRECTORY_FAILED");
    const QDir trial(trialPath);
    require(trial.mkdir("copy"), "D1_TRIAL_COPY_DIRECTORY_FAILED");
    const QDir copy(trial.filePath("copy"));
    cloneSnapshot(snapshot, copy);
    const auto jobPath = trial.filePath("job.json");
    job.insert("build_report", trial.filePath("build.json"));
    job.insert("mapping", trial.filePath("mapping.json"));
    job.insert("domain", trial.filePath("domain.json"));
    const auto mappingSha = write(trial.filePath("mapping.json"), mapping);
    const auto domainSha = write(trial.filePath("domain.json"), domain);
    job.insert("mapping_sha256", mappingSha);
    job.insert("domain_sha256", domainSha);
    const auto jobSha = write(jobPath, job);
    const auto build = runWorker(trial, copy, provider, "build");
    const auto savedSha = verifyTree(copy, snapshot.files, true);
    require(fileDigest(checkedFile(trial, jobPath)) == jobSha, "D1_JOB_CHANGED_AFTER_BUILD");
    const auto reopen = runWorker(trial, copy, provider, "reopen");
    require(verifyTree(copy, snapshot.files, true) == savedSha &&
            fileDigest(checkedFile(trial, jobPath)) == jobSha &&
            fileDigest(checkedFile(trial, trial.filePath("mapping.json"))) == mappingSha &&
            fileDigest(checkedFile(trial, trial.filePath("domain.json"))) == domainSha,
            "D1_REOPEN_CHANGED_FILES");
    for (const auto &report : {build, reopen})
        require(report.value("root_sha256") == savedSha && report.value("source_sha256") == sourceSha &&
                report.value("job_sha256") == jobSha, "D1_NATIVE_REPORT_INPUT_OR_OUTPUT_MISMATCH");
    const auto evidence = verifyNativePair(build, reopen, sourceRoot);
    return {{"root_sha256", savedSha}, {"evidence", evidence}};
}

bool publishNew(const QString &from, const QString &to)
{
#ifdef Q_OS_WIN
    const auto source = QDir::toNativeSeparators(from).toStdWString();
    const auto destination = QDir::toNativeSeparators(to).toStdWString();
    return MoveFileExW(source.c_str(), destination.c_str(), 0);
#elif defined(Q_OS_LINUX)
    const auto source = QFile::encodeName(from);
    const auto destination = QFile::encodeName(to);
    return syscall(SYS_renameat2, AT_FDCWD, source.constData(), AT_FDCWD, destination.constData(),
                   RENAME_NOREPLACE) == 0;
#else
    return false;
#endif
}

QJsonObject execute(const QCommandLineParser &args, QString &quarantine)
{
    const bool attempt = args.isSet("attempt-build");
    require(attempt != args.isSet("dry-run"), "D1_MODE_REQUIRED: --dry-run ou --attempt-build");
    for (const auto &option : args.optionNames()) {
        require(args.optionNames().count(option) == 1, "D1_DUPLICATE_ARGUMENT: " + option);
    }
    require(args.positionalArguments().isEmpty(), "D1_UNEXPECTED_POSITIONAL_ARGUMENT");
    require(args.value("source-sha256") == sourceSha, "D1_INVALID_SOURCE_SHA256");
    require(args.value("operation") == operation, "D1_UNSUPPORTED_OPERATION");
    require(args.value("target") == target, "D1_UNSUPPORTED_TARGET");

    const QDir workspace(QString::fromUtf8(config::workspace));
    require(workspace.canonicalPath() == workspace.path() && !redirected(QFileInfo(workspace.path())),
            "D1_INVALID_WORKSPACE");
    const QDir runtime(workspace.filePath(".runtime"));
    checkedDirectory(workspace, runtime.path());

    const QDir outputs(runtime.filePath("d1-candidates"));
    QString output;
    if (args.isSet("output")) {
        output = canonicalInput(args.value("output"));
        require(QFileInfo(output).absolutePath() == outputs.path(), "D1_OUTPUT_OUTSIDE_PRIVATE_ROOT");
        identifier(QFileInfo(output).fileName());
        checkPath(workspace, output);
        require(!QFileInfo::exists(output), "D1_OUTPUT_ALREADY_EXISTS");
    }
    require(!attempt || !output.isEmpty(), "D1_OUTPUT_REQUIRED");
    const auto provider = attempt ? readProvider() : QString{};
    const auto snapshot = snapshotAt(canonicalInput(args.value("snapshot")), workspace, runtime);
    require(verifyTree(snapshot.copy, snapshot.files) == sourceSha, "D1_SOURCE_ROOT_CHANGED");

    QHash<QString, QString> pins;
    for (const auto &input : config::files) {
        const QString path = QString::fromUtf8(input.path);
        require(fileDigest(checkedFile(workspace, path)) == QString::fromUtf8(input.sha256),
                "D1_DEPLOYMENT_SEAL_MISMATCH: " + path);
        pins.insert(path, QString::fromUtf8(input.sha256));
    }
    const auto evidence = QString::fromUtf8(config::checkout) + "/docs/verification/v3/d1/";
    const auto mapping = evidence + "cartographer_mapping.json";
    const auto domain = evidence + "experimental_domain.json";
    const auto domainBytes = read(domain);
    const auto mappingBytes = read(mapping);
    require(digest(domainBytes) == pins.value(domain) && digest(mappingBytes) == pins.value(mapping),
            "D1_DOMAIN_SEAL_MISMATCH");
    const auto domainObject = parseUniqueObject(domainBytes, domain);
    const auto mappingObject = parseUniqueObject(mappingBytes, mapping);
    require(mappingObject.value("source_sha256") == sourceSha && domainObject.value("source_sha256") == sourceSha &&
            domainObject.value("scope") == "EXPERIMENTAL_PRIVATE_CAD" &&
            domainObject.value("operation") == operation && domainObject.value("target") == target,
            "D1_DOMAIN_NOT_ADMITTED");
    const auto support = domainObject.value("support").toObject();
    const auto translation = support.value("translation_bounds_mm").toObject();
    require(translation.value("min") == QJsonArray{0, 0, 0} && translation.value("max") == QJsonArray{0, 0, 0},
            "D1_TRANSLATION_OUTSIDE_FIXED_DOMAIN");
    const convergence::V3Quaternion nominal{0, 0, 0, 1};
    const auto rotation = convergence::V3RotationBounds::read(support.value("rotation_bounds_deg").toObject());
    require(rotation.min == convergence::V3Angles{0, 0, 0} && rotation.max == rotation.min,
            "D1_ROTATION_OUTSIDE_FIXED_DOMAIN");
    const auto admitted = rotation.admit(nominal, rotation.sample(nominal, {0, 0, 0}));
    auto receipt = boundary();
    receipt.insert("schema", receiptSchema);
    receipt.insert("source_sha256", sourceSha);
    receipt.insert("source_closure_sha256", closureSha);
    receipt.insert("source_files", snapshot.files.size());
    receipt.insert("source_xlinks", 375);
    receipt.insert("operation", operation);
    receipt.insert("target", target);
    receipt.insert("mode", attempt ? "attempt-build" : "dry-run");
    receipt.insert("candidate_count", 0);
    if (!attempt) {
        receipt.insert("status", "PASS");
        return receipt;
    }

    const auto activeReference = workspace.filePath(sourceRoot);
    const auto activeReferenceSha = fileDigest(checkedFile(workspace, activeReference));
    const PrivateOutput privateOutput(runtime.path(), outputs.path());
    checkedDirectory(runtime, outputs.path());
    const auto lockPath = outputs.filePath(".d1.lock");
    checkPath(outputs, lockPath);
    if (QFileInfo::exists(lockPath))
        checkedFile(outputs, lockPath);
    QLockFile lock(lockPath);
    lock.setStaleLockTime(0);
    require(lock.tryLock(), "D1_PRIVATE_ROOT_LOCKED");
    checkPath(workspace, output);
    require(!QFileInfo::exists(output), "D1_OUTPUT_ALREADY_EXISTS");
    QTemporaryDir pending(outputs.filePath(".quarantine-XXXXXX"));
    require(pending.isValid(), "D1_QUARANTINE_CREATE_FAILED");
    pending.setAutoRemove(false);
    quarantine = pending.path();
    checkedDirectory(outputs, quarantine);
    const QDir pendingRoot(quarantine);

    auto job = boundary();
    job.insert("workspace", workspace.path());
    job.insert("entry", sourceRoot);
    job.insert("source_sha256", sourceSha);
    job.insert("native_sha256", snapshot.natives);
    job.insert("occurrence_inventory", snapshot.occurrences);
    job.insert("definition_inventory", snapshot.definitions);
    job.insert("occurrence_inventory_sha256", snapshot.occurrencesSha);
    job.insert("definition_inventory_sha256", snapshot.definitionsSha);
    job.insert("operation", operation);
    job.insert("target", target);
    job.insert("rotation_xyzw", convergence::v3RotationJson(admitted));

    const auto checkSources = [&] {
        checkedDirectory(runtime, snapshot.copy.path());
        require(verifyTree(snapshot.copy, snapshot.files) == sourceSha, "D1_SOURCE_ROOT_CHANGED_AFTER_BUILD");
        snapshot.verifyInventories();
        require(fileDigest(checkedFile(workspace, activeReference)) == activeReferenceSha,
                "D1_ACTIVE_REFERENCE_CHANGED");
        for (auto item = pins.begin(); item != pins.end(); ++item)
            require(fileDigest(checkedFile(workspace, item.key())) == item.value(),
                    "D1_DEPLOYMENT_CHANGED: " + item.key());
    };
    QJsonObject first;
    QJsonObject second;
    try {
        first = nativeTrial(pendingRoot, "trial-a", provider, snapshot, job, mappingBytes, domainBytes);
        second = nativeTrial(pendingRoot, "trial-b", provider, snapshot, job, mappingBytes, domainBytes);
    } catch (...) {
        checkSources();
        throw;
    }
    const auto nativeEvidence = first.value("evidence").toObject();
    checkSources();
    verifyDeterminism(nativeEvidence, second.value("evidence").toObject());

    receipt.insert("status", "PASS");
    receipt.insert("candidate_count", 1);
    receipt.insert("candidate_entry", "copy/" + sourceRoot);
    receipt.insert("candidate_root_sha256", first.value("root_sha256"));
    receipt.insert("repeat_root_sha256", second.value("root_sha256"));
    receipt.insert("semantic_reproducibility", "PASS");
    receipt.insert("active_reference_sha256_before_after", activeReferenceSha);
    receipt.insert("native_evidence", nativeEvidence);
    receipt.insert("finalized_utc", QDateTime::currentDateTimeUtc().toString(Qt::ISODateWithMs));
    const QDir deliverable(pendingRoot.filePath("trial-a"));
    checkedDirectory(outputs, deliverable.path());
    write(deliverable.filePath("receipt.json"), receipt);
    checkPath(workspace, output);
    require(!QFileInfo::exists(output) && publishNew(deliverable.path(), output),
            "D1_ATOMIC_PUBLICATION_FAILED");
    pending.setAutoRemove(true);
    quarantine.clear();
    return receipt;
}

} // namespace
} // namespace d1

int main(int argc, char **argv)
{
    const QCoreApplication app(argc, argv);
    QCommandLineParser args;
    args.setApplicationDescription("EXPERIMENTAL_PRIVATE_CAD sur la copie D.0 scellée.");
    args.addHelpOption();
    args.addOptions({
        {"dry-run", "Vérifier le snapshot et le domaine en lecture seule."},
        {"attempt-build", "Construire puis rouvrir dans une copie privée."},
        {"snapshot", "Dossier du run D.0 qui contient D0-HANDOFF.json et copy/.", "dossier"},
        {"source-sha256", "SHA-256 de la racine D.0.", "sha256"},
        {"operation", "Opération bornée.", "opération", "CREATE_SUPPORT"},
        {"target", "Cible de l’opération.", "identifiant", "anchor:iso-carrier"},
        {"output", "Destination neuve sous .runtime/d1-candidates/.", "dossier"}
    });
    QString quarantine;
    try {
        const auto parsed = args.parse(app.arguments());
        convergence::require(parsed, "D1_INVALID_ARGUMENT: " + args.errorText());
        if (args.isSet("help"))
            args.showHelp();
        QTextStream(stdout) << QJsonDocument(d1::execute(args, quarantine)).toJson();
        return 0;
    } catch (const std::exception &error) {
        auto denial = d1::boundary();
        denial.insert("schema", d1::receiptSchema);
        denial.insert("status", "DENY");
        denial.insert("candidate_count", 0);
        denial.insert("reason", QString::fromUtf8(error.what()));
        if (!quarantine.isEmpty())
            denial.insert("quarantine", quarantine);
        QTextStream(stderr) << QJsonDocument(denial).toJson();
        return 2;
    }
}
