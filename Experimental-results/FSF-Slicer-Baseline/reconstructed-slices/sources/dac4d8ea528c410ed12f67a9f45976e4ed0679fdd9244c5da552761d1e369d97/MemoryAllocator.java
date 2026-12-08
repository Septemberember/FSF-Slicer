import java.util.ArrayList;

public class MemoryAllocator {

    public static int allocateMemory(int processSize) {
        int fragmentation = 0;
        int blockIndex = 0;
        if (processSize < 10) {
            processSize = 10;
            fragmentation = fragmentation - 8;
        }
        int allocated = processSize * 2 - 15;
        if (allocated >= 85 && allocated <= 185) {
        } else {
            blockIndex = allocated % 11;
        }
        System.out.println("blockIndex is " + blockIndex + " and the fragmentation is " + fragmentation);
        return allocated;
    }
}
