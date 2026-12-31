import com.github.benmanes.caffeine.cache.Caffeine;
import com.glencoesoftware.omero.zarr.ZarrPixelBuffer;
import com.glencoesoftware.omero.zarr.ZarrPixelsService;
import com.glencoesoftware.omero.zarr.ZarrStore;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Comparator;
import java.util.zip.DeflaterOutputStream;
import ome.model.core.Pixels;
import software.amazon.awssdk.auth.credentials.AnonymousCredentialsProvider;
import software.amazon.awssdk.regions.Region;
import software.amazon.awssdk.services.s3.S3Client;
import ucar.nc2.stream.NcStreamProto;

/** Build-only compatibility checks on OMERO's final Java classpath, without a network or server. */
class RuntimeLinkage {
    public static void main(String[] args) throws Exception {
        // NetCDF's generated classes must match the installed Protobuf runtime.
        var header = NcStreamProto.Header.newBuilder().setTitle("test").build();
        if (!header.equals(NcStreamProto.Header.parseFrom(header.toByteArray()))) {
            throw new IllegalStateException("NetCDF header changed on round trip");
        }
        try (var client = S3Client.builder().region(Region.US_EAST_1)
                .credentialsProvider(AnonymousCredentialsProvider.create()).build()) {
            if (!"s3".equals(client.serviceName())) {
                throw new IllegalStateException("Unexpected S3 client");
            }
        }
        Path group = Files.createTempDirectory("omero-pixels-");
        try {
            checkPixels(group);
        } finally {
            try (var paths = Files.walk(group)) {
                for (Path path : paths.sorted(Comparator.reverseOrder()).toArray(Path[]::new)) {
                    Files.delete(path);
                }
            }
        }
    }

    private static void checkPixels(Path group) throws IOException, java.net.URISyntaxException,
            dev.zarr.zarrjava.ZarrException {
        Path level = Files.createDirectory(group.resolve("0"));
        Files.writeString(group.resolve(".zgroup"), "{\"zarr_format\":2}");
        Files.writeString(group.resolve(".zattrs"),
                "{\"multiscales\":[{\"version\":\"0.4\",\"axes\":["
                + "{\"name\":\"t\",\"type\":\"time\"},{\"name\":\"c\",\"type\":\"channel\"},"
                + "{\"name\":\"z\",\"type\":\"space\"},{\"name\":\"y\",\"type\":\"space\"},"
                + "{\"name\":\"x\",\"type\":\"space\"}],\"datasets\":[{\"path\":\"0\","
                + "\"coordinateTransformations\":[{\"type\":\"scale\",\"scale\":[1,1,1,1,1]}]}]}]}");
        Files.writeString(level.resolve(".zarray"),
                "{\"zarr_format\":2,\"shape\":[1,1,1,3,4],\"chunks\":[1,1,1,3,4],"
                + "\"order\":\"C\",\"dtype\":\"|u1\",\"filters\":null,"
                + "\"compressor\":{\"id\":\"zlib\",\"level\":1},\"fill_value\":0}");
        byte[] plane = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, (byte) 255};
        try (var out = new DeflaterOutputStream(Files.newOutputStream(level.resolve("0.0.0.0.0")))) {
            out.write(plane);
        }
        var pixels = new Pixels(null, null, 4, 3, 1, 1, 1, "", null);
        var store = new ZarrStore(group.toString());
        try (var reader = new ZarrPixelBuffer(pixels, store, 4, 3,
                Caffeine.newBuilder().maximumSize(0).buildAsync(ZarrPixelsService::getZarrMetadata),
                Caffeine.newBuilder().maximumSize(0).buildAsync(ZarrPixelsService::getZarrArray))) {
            byte[] tile = {6, 7, 10, (byte) 255};
            if (!Arrays.equals(plane, reader.getPlane(0, 0, 0).getData().array())
                    || !Arrays.equals(tile, reader.getTile(0, 0, 0, 2, 1, 2, 2).getData().array())) {
                throw new IllegalStateException("OME-Zarr pixel values changed");
            }
        }
    }
}
