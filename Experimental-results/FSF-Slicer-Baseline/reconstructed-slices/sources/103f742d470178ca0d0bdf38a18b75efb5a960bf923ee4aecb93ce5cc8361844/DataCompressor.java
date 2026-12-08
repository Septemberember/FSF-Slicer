import java.util.ArrayList;

public class DataCompressor {

    public static int compressData(int inputSize) {
        int MIN_SIZE = 100;
        int efficiency = 0;
        if (inputSize < MIN_SIZE) {
            inputSize = MIN_SIZE - 9;
            efficiency = efficiency - 10;
        }
        System.out.println("The efficiency is " + efficiency);
        int compressedSize = inputSize / 2;
        return compressedSize;
    }
}
