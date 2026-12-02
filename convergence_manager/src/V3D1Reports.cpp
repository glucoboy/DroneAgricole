#include "V3D1Reports.hpp"

#include "Files.hpp"

#include <QJsonArray>
#include <QRegularExpression>
#include <cmath>

namespace d1 {
namespace {

using convergence::require;

bool sha256(const QJsonValue &value)
{
    static const QRegularExpression hex("^[a-f0-9]{64}$");
    return hex.match(value.toString()).hasMatch();
}

void verifyReport(const QJsonObject &report, const QString &phase, const QString &entry)
{
    require(report.value("schema") == "v3.d1.native_worker/1" &&
            report.value("status") == "PASS" && report.value("phase") == phase &&
            report.value("entry") == entry && report.value("pid").toInteger() > 0 &&
            report.value("modified_paths") == QJsonArray{entry} && report.value("finalized") == true &&
            report.value("documents_closed") == true && report.value("save_performed") == (phase == "build"),
            "D1_NATIVE_REPORT_INVALID: " + phase);
    const auto candidate = report.value("native_candidate").toObject();
    const auto volume = candidate.value("volume_mm3").toDouble();
    require(candidate.value("object_id").toString().startsWith(entry + '#') &&
            candidate.value("native_type") == "Part::Box" && sha256(candidate.value("shape_sha256")) &&
            std::isfinite(volume) && volume > 0 && sha256(report.value("geometry_identity")),
            "D1_NO_OBSERVABLE_GEOMETRY: " + phase);
    require(sha256(report.value("saved_content_identity")) &&
            sha256(report.value("saved_candidate_brep_sha256")) &&
            sha256(report.value("candidate_occurrence_brep_sha256")),
            "D1_SAVED_CONTENT_IDENTITY_MISSING: " + phase);
    const auto fences = boundary();
    for (auto item = fences.begin(); item != fences.end(); ++item) {
        if (item.key() != "V3_D1_PHYSICAL_ADMISSION")
            require(report.value(item.key()) == item.value() && candidate.value(item.key()) == item.value(),
                    "D1_EXPERIMENTAL_BOUNDARY_MISSING: " + item.key());
    }

    const auto placements = report.value("placements").toObject();
    require(placements.value("inherited") == 2772 && placements.value("unchanged") == 2772 &&
            placements.value("mismatch") == 0, "D1_INHERITED_PLACEMENTS_CHANGED");
    const auto xlinks = report.value("xlinks").toObject();
    require(xlinks.value("serialized") == 375 && xlinks.value("resolved") == 375 &&
            xlinks.value("mismatch") == 0 && sha256(xlinks.value("serialized_identity")),
            "D1_INHERITED_XLINKS_CHANGED");
    const auto breps = report.value("breps").toObject();
    const auto aggregate = breps.value("changed_aggregate").toObject();
    require(breps.value("inherited") == 3531 && breps.value("unchanged") == 3530 &&
            breps.value("unchanged_linked_document_contents") == 136 &&
            sha256(aggregate.value("before_sha256")) && sha256(aggregate.value("after_sha256")) &&
            aggregate.value("before_sha256") != aggregate.value("after_sha256"),
            "D1_INHERITED_BREP_COMPARISON_FAILED");
    const auto collisions = report.value("collisions").toObject();
    require(collisions.value("visible_existing_solids") == 565 && collisions.value("positive_overlap_count") == 0 &&
            collisions.value("exact_pairs").toInt() >= 2, "D1_FORBIDDEN_COLLISION_OR_INCOMPLETE_SCAN");
}

} // namespace

QJsonObject boundary()
{
    return {{"scope", "EXPERIMENTAL_PRIVATE_CAD"},
            {"warning", "DESIGN_HYPOTHESIS_NOT_FOR_MANUFACTURE"},
            {"physical_admission", "DENY"},
            {"V3_D1_PHYSICAL_ADMISSION", "DENY"},
            {"cartographer_reference_mutation", "DENY"},
            {"flight_ready", false}};
}

QJsonObject verifyNativePair(const QJsonObject &build, const QJsonObject &reopen, const QString &entry)
{
    verifyReport(build, "build", entry);
    verifyReport(reopen, "reopen", entry);
    require(build.value("pid") != reopen.value("pid"), "D1_REOPEN_PROCESS_NOT_INDEPENDENT");
    require(build.value("geometry_identity") == reopen.value("geometry_identity") &&
            build.value("saved_content_identity") == reopen.value("saved_content_identity") &&
            build.value("saved_candidate_brep_sha256") == reopen.value("saved_candidate_brep_sha256"),
            "D1_SAVE_REOPEN_NONDETERMINISM");
    require(build.value("native_candidate") == reopen.value("native_candidate") &&
            build.value("xlinks") == reopen.value("xlinks"), "D1_REOPEN_CHANGED_GEOMETRY_OR_LINKS");
    QJsonObject evidence;
    for (const auto &key : {"native_candidate", "geometry_identity", "saved_content_identity", "saved_candidate_brep_sha256",
                            "placements", "xlinks", "breps", "collisions"})
        evidence.insert(key, reopen.value(key));
    evidence.insert("build_occurrence_brep_sha256", build.value("candidate_occurrence_brep_sha256"));
    evidence.insert("reopened_occurrence_brep_sha256", reopen.value("candidate_occurrence_brep_sha256"));
    evidence.insert("build_pid", build.value("pid"));
    evidence.insert("reopen_pid", reopen.value("pid"));
    evidence.insert("modified_paths", reopen.value("modified_paths"));
    return evidence;
}

void verifyDeterminism(const QJsonObject &first, const QJsonObject &second)
{
    require(first.value("geometry_identity") == second.value("geometry_identity") &&
            first.value("saved_content_identity") == second.value("saved_content_identity") &&
            first.value("saved_candidate_brep_sha256") == second.value("saved_candidate_brep_sha256") &&
            first.value("reopened_occurrence_brep_sha256") == second.value("reopened_occurrence_brep_sha256"),
            "D1_REPEATED_SAVE_NONDETERMINISM");
}

} // namespace d1
