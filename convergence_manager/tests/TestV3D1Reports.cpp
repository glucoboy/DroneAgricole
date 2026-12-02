#include "V3D1Reports.hpp"

#include <QJsonArray>
#include <iostream>
#include <stdexcept>

namespace {

const QString entry = "assemblages/candidate.FCStd";
const QString before(64, 'a');
const QString after(64, 'b');

QJsonObject nativeReport(bool build)
{
    auto candidate = d1::boundary();
    candidate.insert("object_id", entry + "#ReferenceBox");
    candidate.insert("volume_mm3", 64);
    candidate.insert("shape_sha256", after);
    candidate.insert("native_type", "Part::Box");
    auto report = d1::boundary();
    report.insert("schema", "v3.d1.native_worker/1");
    report.insert("status", "PASS");
    report.insert("phase", build ? "build" : "reopen");
    report.insert("pid", build ? 100 : 200);
    report.insert("entry", entry);
    report.insert("modified_paths", QJsonArray{entry});
    report.insert("finalized", true);
    report.insert("documents_closed", true);
    report.insert("save_performed", build);
    report.insert("native_candidate", candidate);
    report.insert("geometry_identity", after);
    report.insert("saved_content_identity", after);
    report.insert("saved_candidate_brep_sha256", after);
    report.insert("candidate_occurrence_brep_sha256", build ? before : after);
    report.insert("placements", QJsonObject{{"inherited", 2772}, {"unchanged", 2772}, {"mismatch", 0}});
    report.insert("xlinks", QJsonObject{{"serialized", 375}, {"resolved", 375}, {"mismatch", 0},
                                        {"serialized_identity", before}});
    report.insert("breps", QJsonObject{{"inherited", 3531}, {"unchanged", 3530},
                                       {"unchanged_linked_document_contents", 136},
                                       {"changed_aggregate", QJsonObject{{"before_sha256", before},
                                                                          {"after_sha256", after}}}});
    report.insert("collisions", QJsonObject{{"visible_existing_solids", 565}, {"positive_overlap_count", 0},
                                            {"exact_pairs", 2}});
    return report;
}

template<typename Test>
void refuse(const char *token, Test test)
{
    try {
        test();
    } catch (const std::runtime_error &error) {
        if (QString::fromUtf8(error.what()).startsWith(QString::fromLatin1(token))) {
            std::cout << token << " PASS\n";
            return;
        }
        throw;
    }
    throw std::runtime_error("Refus absent : " + std::string(token));
}

} // namespace

int main()
{
    try {
        const auto build = nativeReport(true);
        const auto reopened = nativeReport(false);
        const auto proof = d1::verifyNativePair(build, reopened, entry);
        d1::verifyDeterminism(proof, proof);

        auto noChange = reopened;
        auto emptyShape = noChange.value("native_candidate").toObject();
        emptyShape.insert("volume_mm3", 0);
        noChange.insert("native_candidate", emptyShape);
        refuse("D1_NO_OBSERVABLE_GEOMETRY", [&] { d1::verifyNativePair(build, noChange, entry); });

        auto collision = reopened;
        auto collisions = collision.value("collisions").toObject();
        collisions.insert("positive_overlap_count", 1);
        collision.insert("collisions", collisions);
        refuse("D1_FORBIDDEN_COLLISION_OR_INCOMPLETE_SCAN", [&] { d1::verifyNativePair(build, collision, entry); });

        auto missingLink = reopened;
        auto links = missingLink.value("xlinks").toObject();
        links.insert("resolved", 374);
        missingLink.insert("xlinks", links);
        refuse("D1_INHERITED_XLINKS_CHANGED", [&] { d1::verifyNativePair(build, missingLink, entry); });

        auto unauthorized = reopened;
        unauthorized.insert("physical_admission", "ALLOW");
        refuse("D1_EXPERIMENTAL_BOUNDARY_MISSING", [&] { d1::verifyNativePair(build, unauthorized, entry); });

        auto incomplete = reopened;
        incomplete.insert("documents_closed", false);
        refuse("D1_NATIVE_REPORT_INVALID", [&] { d1::verifyNativePair(build, incomplete, entry); });

        auto sameWorker = reopened;
        sameWorker.insert("pid", build.value("pid"));
        refuse("D1_REOPEN_PROCESS_NOT_INDEPENDENT", [&] { d1::verifyNativePair(build, sameWorker, entry); });

        auto changedSave = reopened;
        changedSave.insert("saved_content_identity", before);
        refuse("D1_SAVE_REOPEN_NONDETERMINISM", [&] { d1::verifyNativePair(build, changedSave, entry); });

        auto changedBrep = reopened;
        changedBrep.insert("saved_candidate_brep_sha256", before);
        refuse("D1_SAVE_REOPEN_NONDETERMINISM", [&] { d1::verifyNativePair(build, changedBrep, entry); });

        auto changedRepeat = proof;
        changedRepeat.insert("saved_content_identity", before);
        refuse("D1_REPEATED_SAVE_NONDETERMINISM", [&] { d1::verifyDeterminism(proof, changedRepeat); });

        auto changedOccurrence = proof;
        changedOccurrence.insert("reopened_occurrence_brep_sha256", before);
        refuse("D1_REPEATED_SAVE_NONDETERMINISM", [&] { d1::verifyDeterminism(proof, changedOccurrence); });
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
