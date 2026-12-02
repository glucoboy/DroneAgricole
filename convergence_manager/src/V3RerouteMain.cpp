#include "V3Search.hpp"

#include <QCoreApplication>
#include <QFile>
#include <QJsonDocument>

#include <cstdio>
#include <stdexcept>

namespace {

QJsonObject readObject(const QString &path)
{
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly))
        throw std::runtime_error("Entrée de recherche illisible");
    const auto json = QJsonDocument::fromJson(file.readAll());
    if (!json.isObject())
        throw std::runtime_error("Objet JSON attendu");
    return json.object();
}

} // namespace

int main(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    const auto arguments = app.arguments();
    if (arguments.size() != 3) {
        std::fputs("Usage: cartographe_reroute <domaine> <budget>\n", stderr);
        return 2;
    }
    try {
        const auto result = convergence::generateV3RerouteOnly(readObject(arguments[1]), readObject(arguments[2]));
        const auto encoded = QJsonDocument(result).toJson();
        return std::fwrite(encoded.constData(), 1, encoded.size(), stdout) ==
            static_cast<std::size_t>(encoded.size()) ? 0 : 1;
    } catch (const std::exception &error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 2;
    }
}
