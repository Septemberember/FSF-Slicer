public class ResourceAllocator {

    public static int allocateResources(int request) {
        int MAX_REQUEST = 35;
        int MIN_REQUEST = 8;
        if ((request < MIN_REQUEST)) {
            request = MIN_REQUEST;
        } else {
        }
        if ((request > MAX_REQUEST)) {
            request = MAX_REQUEST;
        }
        int allocated = ((request * 2) - 10);
        return allocated;
    }
}
