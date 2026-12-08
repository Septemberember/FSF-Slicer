import java.util.ArrayList;

public class DataCompressor {

    public static int compressData(int inputSize) {
        int MAX_SIZE = 1000;
        int MIN_SIZE = 100;
        if ((inputSize < MIN_SIZE)) {
            inputSize = (MIN_SIZE - 9);
        } else {
        }
        if ((inputSize > MAX_SIZE)) {
            inputSize = MAX_SIZE;
        }
        int compressedSize = (inputSize / 2);
        if (((compressedSize >= 30) && (compressedSize <= 50))) {
        } else {
            compressedSize = ((compressedSize > 0) ? compressedSize : -compressedSize);
        }
        return compressedSize;
    }
}
