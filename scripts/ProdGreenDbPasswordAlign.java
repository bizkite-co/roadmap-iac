import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.sql.Connection;
import java.sql.DriverManager;
import java.util.EnumSet;
import java.util.Set;
import software.amazon.awssdk.regions.Region;
import software.amazon.awssdk.services.secretsmanager.SecretsManagerClient;
import software.amazon.awssdk.services.secretsmanager.model.GetSecretValueRequest;

/** One-time local DB account alignment. Never prints or logs the password. */
public final class ProdGreenDbPasswordAlign {
    private static final String SECRET_ID = "roadmap/prod/mysql-password";
    private static final String MYSQL_DEFAULTS = "/etc/mysql/debian.cnf";

    public static void main(String[] args) throws Exception {
        String password;
        try (SecretsManagerClient client = SecretsManagerClient.builder()
                .region(Region.US_WEST_1).build()) {
            password = client.getSecretValue(GetSecretValueRequest.builder()
                    .secretId(SECRET_ID).build()).secretString();
        }
        if (password == null || password.isEmpty()) {
            throw new IllegalStateException("PROD DB secret is empty.");
        }

        String sqlMode = mysqlQuery("SELECT @@sql_mode");
        String sql = "ALTER USER 'roadmap_dev'@'localhost' IDENTIFIED BY '"
                + quotePassword(password, sqlMode) + "';\n";
        Path sqlFile = Files.createTempFile(Path.of("/dev/shm"), "roadmap-db-secret-", ".sql");
        try {
            Set<PosixFilePermission> ownerOnly = EnumSet.of(
                    PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE);
            Files.setPosixFilePermissions(sqlFile, ownerOnly);
            Files.writeString(sqlFile, sql, StandardCharsets.UTF_8);
            Process alter = new ProcessBuilder("mysql", "--defaults-file=" + MYSQL_DEFAULTS)
                    .redirectInput(sqlFile.toFile())
                    .redirectOutput(ProcessBuilder.Redirect.DISCARD)
                    .redirectError(ProcessBuilder.Redirect.DISCARD)
                    .start();
            if (alter.waitFor() != 0) {
                throw new IllegalStateException("MySQL rejected the local app-password update.");
            }
        } finally {
            Files.deleteIfExists(sqlFile);
        }

        Class.forName("com.mysql.cj.jdbc.Driver");
        String url = "jdbc:mysql://localhost:3306/prs_dev?useSSL=false&allowPublicKeyRetrieval=true";
        try (Connection ignored = DriverManager.getConnection(url, "roadmap_dev", password)) {
            // Successful authentication proves the secret now matches green's local DB account.
        }
        System.out.println("Aligned and verified only PROD-green's local roadmap_dev account; secret value hidden.");
    }

    private static String mysqlQuery(String query) throws Exception {
        Process process = new ProcessBuilder("mysql", "--defaults-file=" + MYSQL_DEFAULTS, "-NBe", query)
                .redirectError(ProcessBuilder.Redirect.DISCARD)
                .start();
        String result = new String(process.getInputStream().readAllBytes(), StandardCharsets.UTF_8).trim();
        if (process.waitFor() != 0) {
            throw new IllegalStateException("Unable to read MySQL SQL mode using the local maintenance account.");
        }
        return result;
    }

    private static String quotePassword(String password, String sqlMode) {
        if (sqlMode.contains("NO_BACKSLASH_ESCAPES")) {
            return password.replace("'", "''");
        }
        return password.replace("\\", "\\\\")
                .replace("'", "\\'")
                .replace("\0", "\\0")
                .replace("\n", "\\n")
                .replace("\r", "\\r")
                .replace("\u001a", "\\Z");
    }
}
